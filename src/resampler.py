"""
Audio Resampling Utilities

Provides streaming resampling for converting between sample rates
used by different audio sources and the Grok API.

Common conversions:
- Phone (16kHz) → Grok (24kHz): ratio = 1.5
- Grok (24kHz) → Phone (16kHz): ratio = 0.667
- Voice PE mic (16kHz) → Grok (24kHz): ratio = 1.5
- Grok (24kHz) → Voice PE speaker (48kHz): ratio = 2.0
"""

import numpy as np
import samplerate


class StreamingResampler:
    """
    Streaming audio resampler using libsamplerate.
    
    Maintains internal state for glitch-free streaming audio conversion.
    Uses high-quality sinc interpolation.
    """
    
    def __init__(self, ratio: float, converter_type: str = 'sinc_medium'):
        """
        Initialize resampler.
        
        Args:
            ratio: Output rate / Input rate (e.g., 1.5 for 16kHz → 24kHz)
            converter_type: Quality setting
                - 'sinc_best': Highest quality, slowest
                - 'sinc_medium': Good balance (recommended)
                - 'sinc_fastest': Fastest sinc
                - 'linear': Linear interpolation (fastest, lowest quality)
        """
        self.ratio = ratio
        self.resampler = samplerate.Resampler(converter_type, channels=1)
    
    def process(self, pcm16_mono: bytes, to_stereo: bool = False) -> bytes:
        """
        Resample PCM16 mono audio.
        
        Args:
            pcm16_mono: Input audio as bytes (16-bit signed little-endian mono)
            to_stereo: If True, duplicate mono to stereo output
            
        Returns:
            Resampled audio as bytes
        """
        if len(pcm16_mono) < 4:
            return b''
        
        # Convert to float32 normalized to [-1, 1]
        samples_in = np.frombuffer(pcm16_mono, dtype=np.int16).astype(np.float32) / 32768.0
        
        if len(samples_in) < 2:
            return b''
        
        # Resample
        samples_out = self.resampler.process(samples_in, self.ratio)
        
        # Convert back to int16
        samples_out = np.clip(samples_out * 32768.0, -32768, 32767).astype(np.int16)
        
        # Optionally convert to stereo
        if to_stereo:
            samples_out = np.column_stack((samples_out, samples_out)).flatten()
        
        return samples_out.tobytes()
    
    def reset(self):
        """Reset resampler state. Call between audio sessions."""
        self.resampler.reset()


# Pre-configured resamplers for common use cases
def phone_to_grok() -> StreamingResampler:
    """16kHz → 24kHz for sending phone audio to Grok."""
    return StreamingResampler(ratio=24000 / 16000)


def grok_to_phone() -> StreamingResampler:
    """24kHz → 16kHz for sending Grok audio to phone."""
    return StreamingResampler(ratio=16000 / 24000)


def grok_to_speaker_48k() -> StreamingResampler:
    """24kHz → 48kHz for Voice PE speaker output."""
    return StreamingResampler(ratio=48000 / 24000)


def convert_stereo_32bit_to_mono_16bit(audio_data: bytes) -> bytes:
    """
    Convert 32-bit stereo audio to 16-bit mono.
    
    Used for Voice PE microphone input which outputs 16kHz stereo 32-bit.
    
    Args:
        audio_data: Raw audio bytes (32-bit signed stereo, little-endian)
        
    Returns:
        16-bit mono audio bytes
    """
    import array
    
    # Ensure we have complete samples (8 bytes per stereo sample)
    trim_len = len(audio_data) - (len(audio_data) % 8)
    audio_data = audio_data[:trim_len]
    
    if len(audio_data) < 8:
        return b''
    
    # Parse as 32-bit signed integers
    samples_32 = array.array('i', audio_data)
    
    # Take every other sample (left channel) and convert to 16-bit
    # Right-shift by 16 to convert 32-bit to 16-bit range
    mono_16 = array.array('h', [samples_32[i] >> 16 for i in range(0, len(samples_32), 2)])
    
    return mono_16.tobytes()
