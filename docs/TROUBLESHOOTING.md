# Troubleshooting Guide

Common issues and solutions when working with Grok Realtime Voice.

## No Audio Output

### Symptom
Grok connects, receives audio, but no audio comes back.

### Solutions

1. **Check modalities configuration**
   
   The most common issue! You MUST include `"audio"` in modalities:
   ```python
   "modalities": ["text", "audio"]  # NOT just ["text"]
   ```

2. **Verify audio format**
   
   Grok outputs 24kHz PCM16 mono. Ensure your player expects this.

3. **Check for `response.audio.delta` events**
   
   Log all events to confirm audio deltas are being received:
   ```python
   async for message in ws:
       event = json.loads(message)
       print(f"Event: {event.get('type')}")
   ```

## Connection Drops

### Symptom
WebSocket disconnects after ~30 seconds of silence.

### Solutions

1. **Enable ping/pong**
   ```python
   ws = await websockets.connect(
       endpoint,
       ping_interval=30,
       ping_timeout=30,
   )
   ```

2. **Handle reconnection**
   ```python
   while True:
       try:
           async for message in ws:
               process(message)
       except ConnectionClosed:
           ws = await reconnect()
   ```

## VAD Not Triggering

### Symptom
`speech_started` event never fires despite speaking.

### Solutions

1. **Lower threshold**
   ```python
   "turn_detection": {
       "threshold": 0.3,  # Lower = more sensitive
   }
   ```

2. **Check audio levels**
   
   Log the max sample value to ensure audio isn't too quiet:
   ```python
   samples = np.frombuffer(audio, dtype=np.int16)
   print(f"Max level: {np.abs(samples).max()}")
   ```
   
   Should be >1000 when speaking.

3. **Verify sample rate**
   
   If your audio is at wrong sample rate, VAD may not work correctly.

## VAD Triggering Too Early

### Symptom
Grok responds before you finish speaking.

### Solutions

1. **Increase silence duration**
   ```python
   "turn_detection": {
       "silence_duration_ms": 2000,  # Wait 2 seconds
   }
   ```

2. **Raise threshold**
   ```python
   "turn_detection": {
       "threshold": 0.6,  # Less sensitive to quiet sounds
   }
   ```

## Garbled Audio

### Symptom
Audio output sounds distorted, choppy, or wrong pitch.

### Solutions

1. **Check byte order**
   
   Audio must be little-endian. On big-endian systems:
   ```python
   samples = samples.byteswap()
   ```

2. **Verify sample rate matching**
   
   If resampling, ensure ratios are correct:
   - Input: Your mic rate → Grok's expected rate
   - Output: Grok's 24kHz → Your speaker rate

3. **Use streaming resampler**
   
   Don't resample per-chunk independently—use a stateful resampler:
   ```python
   resampler = samplerate.Resampler('sinc_medium', channels=1)
   output = resampler.process(input, ratio)
   ```

## Function Calls Not Working

### Symptom
Grok doesn't call your functions, or calls fail.

### Solutions

1. **Check tool definition**
   
   Tools must have correct schema:
   ```python
   {
       "type": "function",  # Required!
       "name": "my_function",
       "description": "Clear description of what it does",
       "parameters": {
           "type": "object",
           "properties": { ... },
           "required": [...]
       }
   }
   ```

2. **Send result correctly**
   
   After function execution:
   ```python
   # 1. Send result
   await ws.send(json.dumps({
       "type": "conversation.item.create",
       "item": {
           "type": "function_call_output",
           "call_id": call_id,  # Must match!
           "output": json.dumps(result)
       }
   }))
   
   # 2. Trigger response
   await ws.send(json.dumps({"type": "response.create"}))
   ```

3. **Return quickly**
   
   If function takes too long (>10s), Grok may timeout. For slow operations, acknowledge immediately and update later.

## High Latency

### Symptom
Noticeable delay between speaking and response.

### Solutions

1. **Reduce silence duration**
   
   Faster response at cost of potential interruption:
   ```python
   "silence_duration_ms": 500
   ```

2. **Stream audio continuously**
   
   Don't wait for large buffers—send small chunks frequently:
   ```python
   CHUNK_MS = 100  # 100ms chunks
   ```

3. **Check network**
   
   WebSocket latency adds up. Test with:
   ```bash
   ping api.x.ai
   ```

## Authentication Errors

### Symptom
Connection rejected with 401/403.

### Solutions

1. **Check API key**
   ```bash
   echo $XAI_API_KEY
   ```

2. **Verify header format**
   ```python
   headers = {"Authorization": f"Bearer {api_key}"}
   ```
   Not `"X-API-Key"` or other formats.

3. **Check API access**
   
   Ensure your xAI account has Realtime API access enabled.

## Memory/Resource Issues

### Symptom
Process memory grows over time, eventually crashes.

### Solutions

1. **Reset resampler between sessions**
   ```python
   def on_session_end():
       resampler.reset()
   ```

2. **Clear audio buffers**
   
   Don't accumulate audio indefinitely:
   ```python
   audio_buffer = audio_buffer[-MAX_SIZE:]
   ```

3. **Close connections properly**
   ```python
   try:
       await ws.close()
   except Exception:
       pass
   ```

## Debug Logging

Enable verbose logging to diagnose issues:

```python
import logging

logging.basicConfig(level=logging.DEBUG)

# Log all WebSocket messages
async for message in ws:
    event = json.loads(message)
    logging.debug(f"← {event['type']}: {json.dumps(event)[:200]}")
```
