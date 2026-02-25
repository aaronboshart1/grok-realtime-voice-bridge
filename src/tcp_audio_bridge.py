#!/usr/bin/env python3
"""
TCP Audio Bridge for ESPHome ↔ Grok Realtime

Bridges audio between ESPHome voice devices (like Voice PE) and the
Grok Realtime API for low-latency voice conversations.

Audio Pipeline:
- Voice PE mic outputs: 16kHz stereo 32-bit (packed as int32)
- Bridge converts to: 16kHz mono 16-bit, then resamples to 24kHz for Grok
- Grok API expects/outputs: 24kHz mono 16-bit PCM
- Bridge resamples output: 24kHz mono → 48kHz stereo for Voice PE speaker

Usage:
    export XAI_API_KEY="your-api-key"
    python tcp_audio_bridge.py

The bridge listens on TCP port 8766 for ESPHome connections.
"""

import asyncio
import base64
import json
import logging
import os
import signal
import sys
from typing import Optional, Dict, Any

import websockets
from websockets.exceptions import ConnectionClosed

from resampler import StreamingResampler, convert_stereo_32bit_to_mono_16bit

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)
logger = logging.getLogger("tcp-bridge")

# Configuration
XAI_API_KEY = os.getenv("XAI_API_KEY")
GROK_ENDPOINT = "wss://api.x.ai/v1/realtime"
TCP_PORT = 8766

# Audio format constants
MIC_SAMPLE_RATE = 16000      # Voice PE microphone
GROK_SAMPLE_RATE = 24000     # Grok API input/output
SPEAKER_SAMPLE_RATE = 48000  # Voice PE speaker

# Resample ratios
INPUT_RATIO = GROK_SAMPLE_RATE / MIC_SAMPLE_RATE   # 1.5x (16kHz → 24kHz)
OUTPUT_RATIO = SPEAKER_SAMPLE_RATE / GROK_SAMPLE_RATE  # 2x (24kHz → 48kHz)

# System prompt for your voice assistant
SYSTEM_PROMPT = """You are a helpful voice assistant.

Speaking Style:
- Keep responses to 1-2 sentences
- Be concise and direct
- Natural conversational flow
- No markdown or lists - just speak naturally
"""

# Optional: Add function tools for extended capabilities
TOOLS = []  # Add your function definitions here


class GrokTCPBridge:
    """TCP audio bridge with automatic recovery."""

    def __init__(self, api_key: str, voice: str = "leo"):
        self.api_key = api_key
        self.voice = voice
        
        self._grok_ws: Optional[websockets.WebSocketClientProtocol] = None
        self._client_writer: Optional[asyncio.StreamWriter] = None
        self._running = False
        self._shutdown = False
        
        # Resamplers
        self._input_resampler = StreamingResampler(ratio=INPUT_RATIO)
        self._output_resampler = StreamingResampler(ratio=OUTPUT_RATIO)
        
        # Stats
        self._stats = {"clients": 0, "reconnects": 0, "errors": 0}

    async def handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        """Handle incoming TCP connection from ESPHome."""
        addr = writer.get_extra_info('peername')
        logger.info(f"✅ Client connected from {addr}")
        self._stats["clients"] += 1
        
        self._client_writer = writer
        self._running = True
        self._shutdown = False
        self._input_resampler.reset()
        self._output_resampler.reset()

        try:
            # Connect to Grok
            if not await self._connect_grok():
                logger.error("Failed to connect to Grok")
                return
            
            # Handle bidirectional streaming
            await asyncio.gather(
                self._client_to_grok(reader),
                self._grok_to_client(),
                return_exceptions=True
            )
        except Exception as e:
            logger.error(f"Client handler error: {e}")
            self._stats["errors"] += 1
        finally:
            self._running = False
            await self._disconnect_grok()
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass
            self._client_writer = None
            logger.info(f"🔌 Client disconnected. Stats: {self._stats}")

    async def _connect_grok(self) -> bool:
        """Connect to Grok and configure session."""
        try:
            logger.info("🔗 Connecting to Grok Realtime...")
            
            self._grok_ws = await websockets.connect(
                GROK_ENDPOINT,
                additional_headers={"Authorization": f"Bearer {self.api_key}"},
                ping_interval=20,
                ping_timeout=10,
            )
            
            # Configure session - MUST include "audio" modality!
            config = {
                "type": "session.update",
                "session": {
                    "modalities": ["text", "audio"],
                    "instructions": SYSTEM_PROMPT,
                    "voice": self.voice,
                    "input_audio_format": "pcm16",
                    "output_audio_format": "pcm16",
                    "turn_detection": {
                        "type": "server_vad",
                        "threshold": 0.5,
                        "prefix_padding_ms": 300,
                        "silence_duration_ms": 800,
                    },
                    "tools": TOOLS,
                },
            }
            
            await self._grok_ws.send(json.dumps(config))
            logger.info(f"✅ Grok session configured (voice: {self.voice})")
            
            # Optional: Send initial greeting
            await asyncio.sleep(0.5)
            await self._grok_ws.send(json.dumps({
                "type": "conversation.item.create",
                "item": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "Say hello briefly."}]
                }
            }))
            await self._grok_ws.send(json.dumps({"type": "response.create"}))
            
            return True
            
        except Exception as e:
            logger.error(f"Grok connection failed: {e}")
            return False

    async def _disconnect_grok(self):
        """Disconnect from Grok."""
        if self._grok_ws:
            try:
                await self._grok_ws.close()
            except Exception:
                pass
            self._grok_ws = None

    async def _client_to_grok(self, reader: asyncio.StreamReader):
        """Read audio from client and forward to Grok."""
        CHUNK_SIZE = 2048
        
        try:
            while self._running and not self._shutdown:
                audio_data = await asyncio.wait_for(reader.read(CHUNK_SIZE), timeout=60)
                
                if not audio_data:
                    logger.info("Client EOF")
                    break
                
                if self._grok_ws and len(audio_data) >= 8:
                    try:
                        # Convert 32-bit stereo to 16-bit mono
                        pcm16_16k = convert_stereo_32bit_to_mono_16bit(audio_data)
                        
                        # Resample 16kHz → 24kHz for Grok
                        pcm16_24k = self._input_resampler.process(pcm16_16k)
                        
                        # Send to Grok
                        audio_b64 = base64.b64encode(pcm16_24k).decode('utf-8')
                        await self._grok_ws.send(json.dumps({
                            "type": "input_audio_buffer.append",
                            "audio": audio_b64,
                        }))
                    except ConnectionClosed:
                        logger.warning("Grok connection lost")
                        break
                    except Exception as e:
                        logger.error(f"Error sending to Grok: {e}")
                        
        except asyncio.TimeoutError:
            logger.warning("Client read timeout")
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error(f"Client read error: {e}")

    async def _grok_to_client(self):
        """Read from Grok and forward to client."""
        try:
            async for message in self._grok_ws:
                if self._shutdown or not self._running:
                    break
                    
                msg = json.loads(message)
                msg_type = msg.get("type", "")
                
                # Audio output
                if msg_type in ("response.audio.delta", "response.output_audio.delta"):
                    audio_b64 = msg.get("delta", "")
                    if audio_b64 and self._client_writer:
                        try:
                            # Grok outputs 24kHz mono
                            audio_24k = base64.b64decode(audio_b64)
                            
                            # Resample to 48kHz stereo for speaker
                            audio_48k_stereo = self._output_resampler.process(
                                audio_24k, to_stereo=True
                            )
                            
                            if audio_48k_stereo:
                                self._client_writer.write(audio_48k_stereo)
                                await self._client_writer.drain()
                        except Exception as e:
                            logger.error(f"Error sending to client: {e}")
                            break
                
                # Transcripts (for logging)
                elif msg_type == "conversation.item.input_audio_transcription.completed":
                    logger.info(f"👤 User: {msg.get('transcript', '')}")
                    
                elif msg_type in ("response.audio_transcript.delta", "response.text.delta"):
                    text = msg.get("delta", "")
                    if text:
                        logger.info(f"🎙️ Assistant: {text}")
                
                # Speech events
                elif msg_type == "input_audio_buffer.speech_started":
                    logger.info(">>> Speech detected")
                    
                elif msg_type == "input_audio_buffer.speech_stopped":
                    logger.info(">>> Processing...")
                    await self._grok_ws.send(json.dumps({"type": "response.create"}))
                
                # Response complete
                elif msg_type == "response.done":
                    status = msg.get("response", {}).get("status", "unknown")
                    logger.info(f">>> Response complete ({status})")
                
                # Errors
                elif msg_type == "error":
                    logger.error(f"❌ Grok error: {msg.get('error', {})}")
                    self._stats["errors"] += 1
                    
        except ConnectionClosed as e:
            logger.warning(f"Grok connection closed: {e}")
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error(f"Grok read error: {e}")

    def shutdown(self):
        """Signal shutdown."""
        logger.info("Shutdown requested")
        self._shutdown = True
        self._running = False


async def main():
    if not XAI_API_KEY:
        logger.error("❌ XAI_API_KEY not set!")
        sys.exit(1)
    
    bridge = GrokTCPBridge(api_key=XAI_API_KEY, voice="leo")
    
    # Handle signals
    loop = asyncio.get_event_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, bridge.shutdown)
    
    server = await asyncio.start_server(bridge.handle_client, '0.0.0.0', TCP_PORT)
    
    addr = server.sockets[0].getsockname()
    logger.info("=" * 50)
    logger.info("  Grok Voice Bridge")
    logger.info("=" * 50)
    logger.info(f"  Listening: {addr[0]}:{addr[1]}")
    logger.info(f"  Input: {MIC_SAMPLE_RATE}Hz → {GROK_SAMPLE_RATE}Hz")
    logger.info(f"  Output: {GROK_SAMPLE_RATE}Hz → {SPEAKER_SAMPLE_RATE}Hz stereo")
    logger.info(f"  Voice: {bridge.voice}")
    logger.info("  Ready for connections")
    logger.info("=" * 50)
    
    try:
        async with server:
            await server.serve_forever()
    except asyncio.CancelledError:
        pass
    finally:
        logger.info("Bridge shutdown complete")


if __name__ == "__main__":
    asyncio.run(main())
