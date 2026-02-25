# Grok Realtime API Protocol Reference

Detailed documentation of the WebSocket protocol for Grok's Realtime API.

## Connection

```
Endpoint: wss://api.x.ai/v1/realtime
Headers:
  Authorization: Bearer <API_KEY>
```

## Message Format

All messages are JSON objects with a `type` field.

## Client → Server Events

### session.update

Configure the session. **Send immediately after connecting.**

```json
{
  "type": "session.update",
  "session": {
    "modalities": ["text", "audio"],
    "instructions": "System prompt here",
    "voice": "leo",
    "input_audio_format": "pcm16",
    "output_audio_format": "pcm16",
    "input_audio_transcription": {
      "model": "whisper-1"
    },
    "turn_detection": {
      "type": "server_vad",
      "threshold": 0.5,
      "prefix_padding_ms": 300,
      "silence_duration_ms": 800
    },
    "tools": []
  }
}
```

**Critical fields:**

| Field | Required | Notes |
|-------|----------|-------|
| `modalities` | Yes | Must include `"audio"` for voice! |
| `voice` | Yes | `rex`, `ara`, `sal`, `eve`, `leo` |
| `turn_detection.type` | Yes | Use `"server_vad"` for automatic |

### input_audio_buffer.append

Send audio data.

```json
{
  "type": "input_audio_buffer.append",
  "audio": "<base64-encoded-pcm16>"
}
```

Audio format: 16-bit signed little-endian PCM, mono.

### input_audio_buffer.commit

Signal end of audio input (manual mode).

```json
{
  "type": "input_audio_buffer.commit"
}
```

### input_audio_buffer.clear

Clear the audio buffer.

```json
{
  "type": "input_audio_buffer.clear"
}
```

### response.create

Request a response from Grok.

```json
{
  "type": "response.create",
  "response": {
    "modalities": ["text", "audio"]
  }
}
```

If `response` is omitted, uses session defaults.

### response.cancel

Cancel an in-progress response.

```json
{
  "type": "response.cancel"
}
```

### conversation.item.create

Add an item to the conversation.

**Text message:**
```json
{
  "type": "conversation.item.create",
  "item": {
    "type": "message",
    "role": "user",
    "content": [
      {"type": "input_text", "text": "Hello"}
    ]
  }
}
```

**Function call output:**
```json
{
  "type": "conversation.item.create",
  "item": {
    "type": "function_call_output",
    "call_id": "call_abc123",
    "output": "{\"result\": \"data here\"}"
  }
}
```

## Server → Client Events

### session.created

Session initialized.

```json
{
  "type": "session.created",
  "session": {
    "id": "sess_abc123",
    "model": "grok-2-realtime",
    ...
  }
}
```

### session.updated

Session configuration accepted.

```json
{
  "type": "session.updated",
  "session": { ... }
}
```

### input_audio_buffer.speech_started

VAD detected speech start.

```json
{
  "type": "input_audio_buffer.speech_started",
  "audio_start_ms": 1234
}
```

### input_audio_buffer.speech_stopped

VAD detected speech end.

```json
{
  "type": "input_audio_buffer.speech_stopped",
  "audio_end_ms": 5678
}
```

**Action:** Send `response.create` to get Grok's reply.

### response.created

Response generation started.

```json
{
  "type": "response.created",
  "response": {
    "id": "resp_abc123",
    "status": "in_progress"
  }
}
```

### response.audio.delta

Audio response chunk.

```json
{
  "type": "response.audio.delta",
  "response_id": "resp_abc123",
  "delta": "<base64-pcm16>"
}
```

Note: May also appear as `response.output_audio.delta`.

### response.audio_transcript.delta

Text transcript of audio response.

```json
{
  "type": "response.audio_transcript.delta",
  "delta": "Hello, how"
}
```

### response.text.delta

Text response chunk (if text modality enabled).

```json
{
  "type": "response.text.delta",
  "delta": "Hello"
}
```

### response.function_call_arguments.delta

Streaming function call arguments.

```json
{
  "type": "response.function_call_arguments.delta",
  "call_id": "call_abc123",
  "delta": "{\"query\":"
}
```

### response.function_call_arguments.done

Function call complete.

```json
{
  "type": "response.function_call_arguments.done",
  "call_id": "call_abc123",
  "name": "search_memory",
  "arguments": "{\"query\": \"user preferences\"}"
}
```

**Action:** Execute function, send result via `conversation.item.create`.

### response.done

Response generation complete.

```json
{
  "type": "response.done",
  "response": {
    "id": "resp_abc123",
    "status": "completed",
    "output": [...]
  }
}
```

Status values: `completed`, `cancelled`, `failed`, `incomplete`.

### conversation.item.input_audio_transcription.completed

User speech transcription.

```json
{
  "type": "conversation.item.input_audio_transcription.completed",
  "transcript": "What's the weather today?"
}
```

### error

Error occurred.

```json
{
  "type": "error",
  "error": {
    "type": "invalid_request_error",
    "code": "invalid_audio_format",
    "message": "Audio must be PCM16"
  }
}
```

## Function Calling Flow

1. Define tools in `session.update`
2. User speaks / sends audio
3. Grok decides to call function → `response.function_call_arguments.done`
4. Client executes function
5. Client sends result via `conversation.item.create` (type: `function_call_output`)
6. Client sends `response.create` to continue
7. Grok responds with function result incorporated

## Audio Specifications

| Direction | Format | Sample Rate | Channels | Bit Depth |
|-----------|--------|-------------|----------|-----------|
| Input | PCM | 16kHz or 24kHz | Mono | 16-bit |
| Output | PCM | 24kHz | Mono | 16-bit |

Byte order: Little-endian (standard for x86/ARM).

## VAD Parameters

| Parameter | Range | Description |
|-----------|-------|-------------|
| `threshold` | 0.0-1.0 | Speech detection sensitivity |
| `prefix_padding_ms` | 0-1000 | Audio to keep before speech |
| `silence_duration_ms` | 0-5000 | Silence before end detection |

Recommended starting values:
- Normal conversation: threshold=0.5, silence=800ms
- Noisy environment: threshold=0.6-0.7
- Slow speaker: silence=2000-4000ms
