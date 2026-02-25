# Grok Realtime Voice Bridge

Build real-time voice assistants using xAI's Grok Realtime API. This project demonstrates two approaches for streaming bidirectional audio to Grok:

1. **TCP Bridge** — For embedded devices (ESPHome, Voice PE hardware)
2. **WebSocket Gateway** — For phone/web clients

Both achieve ~200ms latency voice conversations with Grok.

## Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│                     Grok Realtime API                           │
│                  wss://api.x.ai/v1/realtime                     │
└─────────────────────────────────────────────────────────────────┘
                              ▲
                              │ WebSocket
                              │ (24kHz PCM16)
                              │
        ┌─────────────────────┴─────────────────────┐
        │                                           │
        ▼                                           ▼
┌───────────────────┐                   ┌───────────────────┐
│   TCP Bridge      │                   │  WebSocket        │
│   (Port 8766)     │                   │  Gateway          │
│                   │                   │  (Port 8767)      │
│ • ESPHome devices │                   │ • Phone apps      │
│ • Voice PE        │                   │ • Web clients     │
│ • Embedded Linux  │                   │ • Any WS client   │
└───────────────────┘                   └───────────────────┘
        ▲                                           ▲
        │ TCP                                       │ WebSocket
        │ (48kHz stereo)                            │ (16kHz mono)
        │                                           │
┌───────────────────┐                   ┌───────────────────┐
│   Voice PE        │                   │   iOS/Android     │
│   Hardware        │                   │   Phone App       │
└───────────────────┘                   └───────────────────┘
```

## Audio Pipeline

### TCP Bridge (for Voice PE / ESPHome)

```
Input:  Voice PE mic (16kHz stereo 32-bit)
          → Convert to 16kHz mono 16-bit
          → Resample to 24kHz mono (for Grok)
          
Output: Grok response (24kHz mono 16-bit)
          → Resample to 48kHz stereo (for speaker)
          → Send to Voice PE
```

### WebSocket Gateway (for phones)

```
Input:  Phone mic (16kHz mono 16-bit PCM)
          → Forward directly to Grok (no resampling needed*)
          
Output: Grok response (24kHz mono → resampled to 16kHz)
          → Send to phone

* Grok accepts 16kHz input; output is 24kHz
```

## Quick Start

### Prerequisites

- Python 3.9+
- xAI API key with Realtime access
- For TCP bridge: ESPHome device with audio support
- For WebSocket gateway: Any WebSocket client

### Installation

```bash
git clone https://github.com/yourusername/grok-realtime-voice-bridge
cd grok-realtime-voice-bridge

python -m venv venv
source venv/bin/activate
pip install -r requirements.txt

export XAI_API_KEY="your-api-key"
```

### Run TCP Bridge (for Voice PE)

```bash
python src/tcp_audio_bridge.py
# Listens on port 8766
```

### Run WebSocket Gateway (for phones)

```bash
python src/voice_gateway.py
# Listens on port 8767
```

## Grok Realtime API Basics

### Connection

```python
import websockets

ws = await websockets.connect(
    "wss://api.x.ai/v1/realtime",
    additional_headers={"Authorization": f"Bearer {api_key}"}
)
```

### Session Configuration

```python
config = {
    "type": "session.update",
    "session": {
        "modalities": ["text", "audio"],  # CRITICAL: must include "audio"!
        "instructions": "Your system prompt here",
        "voice": "leo",  # Options: rex, ara, sal, eve, leo
        "input_audio_format": "pcm16",
        "output_audio_format": "pcm16",
        "turn_detection": {
            "type": "server_vad",
            "threshold": 0.5,
            "prefix_padding_ms": 300,
            "silence_duration_ms": 800,
        },
        "tools": [],  # Function definitions
    },
}
await ws.send(json.dumps(config))
```

### Sending Audio

```python
import base64

# Audio must be PCM16 mono at expected sample rate
audio_b64 = base64.b64encode(pcm16_bytes).decode('utf-8')
await ws.send(json.dumps({
    "type": "input_audio_buffer.append",
    "audio": audio_b64,
}))
```

### Receiving Events

```python
async for message in ws:
    event = json.loads(message)
    event_type = event.get("type", "")
    
    if event_type == "response.audio.delta":
        # Audio response chunk
        audio = base64.b64decode(event["delta"])
        play_audio(audio)
    
    elif event_type == "input_audio_buffer.speech_started":
        # VAD detected speech
        pass
    
    elif event_type == "input_audio_buffer.speech_stopped":
        # Speech ended, trigger response
        await ws.send(json.dumps({"type": "response.create"}))
    
    elif event_type == "response.function_call_arguments.done":
        # Function call completed
        call_id = event["call_id"]
        func_name = event["name"]
        args = json.loads(event["arguments"])
        # Handle function, send result back
```

## Function Calling

Grok Realtime supports function calling for extending capabilities:

```python
tools = [
    {
        "type": "function",
        "name": "search_memory",
        "description": "Search for information in memory",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "What to search for"
                }
            },
            "required": ["query"]
        }
    }
]

# Include in session config
config["session"]["tools"] = tools
```

### Returning Function Results

```python
# After executing the function:
await ws.send(json.dumps({
    "type": "conversation.item.create",
    "item": {
        "type": "function_call_output",
        "call_id": call_id,
        "output": json.dumps({"result": "your result here"})
    }
}))

# Trigger response with the result
await ws.send(json.dumps({"type": "response.create"}))
```

## Voice Activity Detection (VAD)

Grok provides server-side VAD. Key parameters:

| Parameter | Description | Recommended |
|-----------|-------------|-------------|
| `threshold` | Speech detection sensitivity (0.0-1.0) | 0.5-0.6 |
| `prefix_padding_ms` | Audio to include before speech | 300-500 |
| `silence_duration_ms` | Silence before triggering response | 800-2500 |

For patient listening (slow speakers, dictation):
```python
"turn_detection": {
    "type": "server_vad",
    "threshold": 0.65,
    "silence_duration_ms": 4000,  # 4 seconds
}
```

## Audio Resampling

Use `samplerate` library for high-quality streaming resampling:

```python
import samplerate
import numpy as np

class StreamingResampler:
    def __init__(self, ratio: float):
        self.ratio = ratio
        self.resampler = samplerate.Resampler('sinc_medium', channels=1)
    
    def process(self, pcm16_mono: bytes) -> bytes:
        # Convert to float32
        samples = np.frombuffer(pcm16_mono, dtype=np.int16).astype(np.float32) / 32768.0
        
        # Resample
        resampled = self.resampler.process(samples, self.ratio)
        
        # Convert back to int16
        output = np.clip(resampled * 32768.0, -32768, 32767).astype(np.int16)
        return output.tobytes()
```

## Available Voices

| Voice | Description |
|-------|-------------|
| `rex` | Male, confident |
| `ara` | Female, warm |
| `sal` | Neutral, smooth |
| `eve` | Female, energetic |
| `leo` | Male, authoritative (British) |

## Event Types Reference

### Input Events (Client → Grok)

| Event | Description |
|-------|-------------|
| `session.update` | Configure session |
| `input_audio_buffer.append` | Send audio chunk |
| `input_audio_buffer.commit` | Signal end of audio input |
| `response.create` | Trigger response generation |
| `response.cancel` | Cancel current response |
| `conversation.item.create` | Add message/function result |

### Output Events (Grok → Client)

| Event | Description |
|-------|-------------|
| `session.created` | Session initialized |
| `session.updated` | Config accepted |
| `input_audio_buffer.speech_started` | VAD detected speech |
| `input_audio_buffer.speech_stopped` | Speech ended |
| `response.created` | Response started |
| `response.audio.delta` | Audio chunk |
| `response.text.delta` | Text transcript chunk |
| `response.function_call_arguments.done` | Function call ready |
| `response.done` | Response complete |
| `error` | Error occurred |

## Tips & Gotchas

1. **Always include `modalities: ["text", "audio"]`** — Without this, Grok defaults to text-only mode.

2. **Handle reconnection** — WebSocket connections can drop. Implement exponential backoff retry.

3. **Trigger response on speech end** — When you receive `speech_stopped`, send `response.create` to get Grok's reply.

4. **Audio format matters** — Grok expects little-endian PCM16. Check your byte order.

5. **Function calls pause audio** — While Grok waits for function results, audio output pauses. Return results quickly.

## Project Structure

```
grok-realtime-voice-bridge/
├── README.md
├── requirements.txt
├── src/
│   ├── tcp_audio_bridge.py    # For Voice PE / ESPHome
│   ├── voice_gateway.py       # WebSocket server for phones
│   ├── grok_session.py        # Grok API wrapper
│   └── resampler.py           # Audio resampling utilities
├── examples/
│   ├── simple_client.py       # Minimal WebSocket client
│   └── esphome_config.yaml    # ESPHome configuration
└── docs/
    ├── PROTOCOL.md            # Detailed protocol docs
    └── TROUBLESHOOTING.md     # Common issues
```

## License

MIT

## Acknowledgments

- [xAI](https://x.ai) for the Grok Realtime API
- [ESPHome](https://esphome.io) for Voice PE support
- [samplerate](https://github.com/tuxu/python-samplerate) for audio resampling
