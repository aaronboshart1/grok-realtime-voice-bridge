"""
Grok Realtime API Session Wrapper

Manages WebSocket connection to Grok's Realtime API with
function calling support.
"""

import asyncio
import base64
import json
import logging
import os
from typing import Optional, Dict, Any, List, AsyncIterator
from dataclasses import dataclass, field

import websockets
from websockets.exceptions import ConnectionClosed

logger = logging.getLogger("grok-session")

GROK_ENDPOINT = "wss://api.x.ai/v1/realtime"


@dataclass
class GrokEvent:
    """Parsed event from Grok."""
    type: str
    data: Dict[str, Any] = field(default_factory=dict)
    
    @property
    def audio_delta(self) -> Optional[bytes]:
        """Get decoded audio delta if this is an audio event."""
        if self.type in ("response.audio.delta", "response.output_audio.delta"):
            b64 = self.data.get("delta", "")
            if b64:
                return base64.b64decode(b64)
        return None
    
    @property
    def text_delta(self) -> Optional[str]:
        """Get text delta if this is a text/transcript event."""
        if self.type in ("response.text.delta", 
                         "response.audio_transcript.delta",
                         "response.output_audio_transcript.delta"):
            return self.data.get("delta", "")
        return None
    
    @property
    def function_call(self) -> Optional[Dict[str, Any]]:
        """Get function call info if this is a function call completion event."""
        if self.type == "response.function_call_arguments.done":
            return {
                "call_id": self.data.get("call_id", ""),
                "name": self.data.get("name", ""),
                "arguments": self.data.get("arguments", "{}")
            }
        return None
    
    @property
    def is_speech_started(self) -> bool:
        return self.type == "input_audio_buffer.speech_started"
    
    @property
    def is_speech_stopped(self) -> bool:
        return self.type == "input_audio_buffer.speech_stopped"
    
    @property
    def is_response_done(self) -> bool:
        return self.type == "response.done"
    
    @property
    def transcript(self) -> Optional[str]:
        """Get user transcript if this is a transcription event."""
        if self.type == "conversation.item.input_audio_transcription.completed":
            return self.data.get("transcript", "")
        return None
    
    @property
    def error(self) -> Optional[Dict[str, Any]]:
        """Get error info if this is an error event."""
        if self.type == "error":
            return self.data.get("error", {})
        return None


class GrokSession:
    """
    Manages a connection to the Grok Realtime API.
    
    Handles:
    - WebSocket connection and reconnection
    - Session configuration (voice, modalities, tools)
    - Audio streaming (input and output)
    - Function call handling
    - VAD (Voice Activity Detection) events
    """
    
    def __init__(self, api_key: str, system_prompt: str, 
                 tools: Optional[List[Dict]] = None,
                 voice: str = "leo"):
        self.api_key = api_key
        self.system_prompt = system_prompt
        self.tools = tools or []
        self.voice = voice
        
        self.ws: Optional[websockets.WebSocketClientProtocol] = None
        self.session_id: Optional[str] = None
        self._connected = False
        self._stats = {
            "audio_bytes_sent": 0,
            "audio_bytes_received": 0,
            "function_calls": 0,
            "reconnects": 0
        }
    
    @property
    def connected(self) -> bool:
        return self._connected and self.ws is not None
    
    async def connect(self) -> bool:
        """Connect to Grok Realtime API."""
        try:
            logger.info("Connecting to Grok Realtime...")
            
            self.ws = await websockets.connect(
                GROK_ENDPOINT,
                additional_headers={"Authorization": f"Bearer {self.api_key}"},
                ping_interval=30,
                ping_timeout=30,
                close_timeout=10,
            )
            
            self._connected = True
            logger.info("Connected to Grok Realtime")
            return True
            
        except Exception as e:
            logger.error(f"Failed to connect to Grok: {e}")
            self._connected = False
            return False

    async def connect_with_retry(self, max_retries: int = 5, initial_delay: float = 1.0) -> bool:
        """Connect with exponential backoff."""
        delay = initial_delay

        for attempt in range(max_retries + 1):
            if await self.connect():
                if attempt > 0:
                    logger.info(f"Grok connected after {attempt + 1} attempts")
                    self._stats["reconnects"] += 1
                return True

            if attempt < max_retries:
                logger.warning(f"Retrying in {delay:.1f}s (attempt {attempt + 1}/{max_retries})")
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30.0)

        logger.error(f"Failed to connect after {max_retries + 1} attempts")
        return False

    async def configure(self, system_prompt: Optional[str] = None,
                       tools: Optional[List[Dict]] = None) -> bool:
        """
        Configure the Grok session.
        
        CRITICAL: Must include modalities: ["text", "audio"] or it defaults to text-only!
        """
        if not self.ws:
            logger.error("Cannot configure: not connected")
            return False
        
        prompt = system_prompt or self.system_prompt
        tool_list = tools or self.tools
        
        config = {
            "type": "session.update",
            "session": {
                "modalities": ["text", "audio"],  # CRITICAL!
                "instructions": prompt,
                "voice": self.voice,
                "input_audio_format": "pcm16",
                "output_audio_format": "pcm16",
                "turn_detection": {
                    "type": "server_vad",
                    "threshold": 0.5,
                    "prefix_padding_ms": 300,
                    "silence_duration_ms": 800,
                },
                "tools": tool_list,
            },
        }
        
        await self.ws.send(json.dumps(config))
        logger.info(f"Sent session config ({len(tool_list)} tools)")
        return True
    
    async def send_audio(self, audio_data: bytes) -> None:
        """Send audio chunk to Grok (PCM16 mono)."""
        if not self.ws:
            return
        
        audio_b64 = base64.b64encode(audio_data).decode('utf-8')
        
        try:
            await self.ws.send(json.dumps({
                "type": "input_audio_buffer.append",
                "audio": audio_b64,
            }))
            self._stats["audio_bytes_sent"] += len(audio_data)
        except Exception as e:
            logger.error(f"Failed to send audio: {e}")
    
    async def commit_audio(self) -> None:
        """Commit the audio buffer (signal end of input)."""
        if not self.ws:
            return
        await self.ws.send(json.dumps({"type": "input_audio_buffer.commit"}))
    
    async def trigger_response(self) -> None:
        """Force Grok to generate a response."""
        if not self.ws:
            return
        await self.ws.send(json.dumps({"type": "response.create"}))
    
    async def cancel_response(self) -> None:
        """Cancel any in-progress response."""
        if not self.ws:
            return
        await self.ws.send(json.dumps({"type": "response.cancel"}))
    
    async def send_function_result(self, call_id: str, result: str) -> None:
        """Send function call result back to Grok."""
        if not self.ws:
            return
        
        await self.ws.send(json.dumps({
            "type": "conversation.item.create",
            "item": {
                "type": "function_call_output",
                "call_id": call_id,
                "output": result
            }
        }))
        
        # Trigger response with the result
        await self.ws.send(json.dumps({"type": "response.create"}))
        self._stats["function_calls"] += 1
    
    async def send_text(self, text: str, trigger_response: bool = True) -> None:
        """Send a text message to Grok."""
        if not self.ws:
            return
        
        await self.ws.send(json.dumps({
            "type": "conversation.item.create",
            "item": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": text}]
            }
        }))
        
        if trigger_response:
            await self.trigger_response()
    
    async def receive(self) -> AsyncIterator[GrokEvent]:
        """Async generator that yields events from Grok."""
        if not self.ws:
            return
        
        try:
            async for message in self.ws:
                msg = json.loads(message)
                msg_type = msg.get("type", "")
                
                if msg_type in ("response.audio.delta", "response.output_audio.delta"):
                    delta = msg.get("delta", "")
                    if delta:
                        self._stats["audio_bytes_received"] += len(base64.b64decode(delta))
                
                yield GrokEvent(type=msg_type, data=msg)
                
        except ConnectionClosed as e:
            logger.warning(f"Grok connection closed: {e}")
            self._connected = False
        except Exception as e:
            logger.error(f"Error receiving from Grok: {e}")
            self._connected = False
    
    async def disconnect(self) -> None:
        """Disconnect from Grok."""
        if self.ws:
            try:
                await self.ws.close()
            except Exception:
                pass
            self.ws = None
        self._connected = False
        logger.info("Disconnected from Grok")
    
    def get_stats(self) -> Dict[str, Any]:
        """Get session statistics."""
        return {**self._stats, "connected": self._connected}
