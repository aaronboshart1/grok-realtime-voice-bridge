#!/usr/bin/env python3
"""
Simple Grok Realtime Voice Client

Minimal example showing how to:
1. Connect to Grok Realtime API
2. Send microphone audio
3. Play response audio

Requirements:
    pip install websockets sounddevice numpy

Usage:
    export XAI_API_KEY="your-api-key"
    python simple_client.py
"""

import asyncio
import base64
import json
import os
import sys
import signal

import numpy as np
import sounddevice as sd
import websockets

# Configuration
GROK_ENDPOINT = "wss://api.x.ai/v1/realtime"
SAMPLE_RATE = 16000  # Grok accepts 16kHz input
CHUNK_DURATION = 0.1  # 100ms chunks


class VoiceClient:
    def __init__(self, api_key: str):
        self.api_key = api_key
        self.ws = None
        self.running = False
        self.audio_queue = asyncio.Queue()
    
    async def connect(self):
        """Connect and configure Grok session."""
        print("🔗 Connecting to Grok Realtime...")
        
        self.ws = await websockets.connect(
            GROK_ENDPOINT,
            additional_headers={"Authorization": f"Bearer {self.api_key}"},
            ping_interval=30,
        )
        
        # Configure session - MUST include "audio" in modalities!
        config = {
            "type": "session.update",
            "session": {
                "modalities": ["text", "audio"],
                "instructions": "You are a helpful voice assistant. Keep responses brief.",
                "voice": "leo",
                "input_audio_format": "pcm16",
                "output_audio_format": "pcm16",
                "turn_detection": {
                    "type": "server_vad",
                    "threshold": 0.5,
                    "silence_duration_ms": 800,
                },
            },
        }
        await self.ws.send(json.dumps(config))
        print("✅ Connected and configured")
    
    def audio_callback(self, indata, frames, time, status):
        """Called by sounddevice when audio is available."""
        if status:
            print(f"Audio status: {status}")
        
        # Convert float32 to int16
        audio_int16 = (indata[:, 0] * 32767).astype(np.int16)
        
        # Queue for async sending
        try:
            self.audio_queue.put_nowait(audio_int16.tobytes())
        except asyncio.QueueFull:
            pass
    
    async def send_audio(self):
        """Send queued audio to Grok."""
        while self.running:
            try:
                audio = await asyncio.wait_for(self.audio_queue.get(), timeout=0.1)
                
                if self.ws:
                    audio_b64 = base64.b64encode(audio).decode('utf-8')
                    await self.ws.send(json.dumps({
                        "type": "input_audio_buffer.append",
                        "audio": audio_b64,
                    }))
            except asyncio.TimeoutError:
                continue
            except Exception as e:
                print(f"Send error: {e}")
                break
    
    async def receive_events(self):
        """Receive and handle events from Grok."""
        output_stream = sd.OutputStream(
            samplerate=24000,  # Grok outputs 24kHz
            channels=1,
            dtype=np.int16,
        )
        output_stream.start()
        
        try:
            async for message in self.ws:
                event = json.loads(message)
                event_type = event.get("type", "")
                
                # Audio response
                if event_type in ("response.audio.delta", "response.output_audio.delta"):
                    audio = base64.b64decode(event.get("delta", ""))
                    if audio:
                        samples = np.frombuffer(audio, dtype=np.int16)
                        output_stream.write(samples)
                
                # Speech detected
                elif event_type == "input_audio_buffer.speech_started":
                    print("🎤 Listening...")
                
                # Speech ended - trigger response
                elif event_type == "input_audio_buffer.speech_stopped":
                    print("⏳ Processing...")
                    await self.ws.send(json.dumps({"type": "response.create"}))
                
                # Transcript
                elif event_type == "conversation.item.input_audio_transcription.completed":
                    print(f"You: {event.get('transcript', '')}")
                
                elif event_type in ("response.audio_transcript.delta", "response.text.delta"):
                    text = event.get("delta", "")
                    if text:
                        print(text, end="", flush=True)
                
                # Response complete
                elif event_type == "response.done":
                    print("\n✅ Ready")
                
                # Errors
                elif event_type == "error":
                    print(f"❌ Error: {event.get('error', {})}")
                    
        finally:
            output_stream.stop()
            output_stream.close()
    
    async def run(self):
        """Main run loop."""
        await self.connect()
        self.running = True
        
        # Start microphone input
        chunk_samples = int(SAMPLE_RATE * CHUNK_DURATION)
        input_stream = sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype=np.float32,
            blocksize=chunk_samples,
            callback=self.audio_callback,
        )
        
        print("🎙️ Microphone ready - speak when ready")
        print("   Press Ctrl+C to quit\n")
        
        input_stream.start()
        
        try:
            await asyncio.gather(
                self.send_audio(),
                self.receive_events(),
            )
        finally:
            input_stream.stop()
            input_stream.close()
            if self.ws:
                await self.ws.close()
    
    def stop(self):
        self.running = False


async def main():
    api_key = os.getenv("XAI_API_KEY")
    if not api_key:
        print("❌ Set XAI_API_KEY environment variable")
        sys.exit(1)
    
    client = VoiceClient(api_key)
    
    # Handle Ctrl+C
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, client.stop)
    
    try:
        await client.run()
    except Exception as e:
        print(f"Error: {e}")


if __name__ == "__main__":
    asyncio.run(main())
