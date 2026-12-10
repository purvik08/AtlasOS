"""Atlas OS voice module."""

from atlas.voice.audio import AudioBackend, AudioDevice, SounddeviceBackend
from atlas.voice.core import VoiceConfig, VoiceManager

__all__ = [
    "AudioBackend",
    "AudioDevice",
    "SounddeviceBackend",
    "VoiceConfig",
    "VoiceManager",
]
