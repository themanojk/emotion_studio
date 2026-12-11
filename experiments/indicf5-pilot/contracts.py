"""Hindi, Tamil and Marathi reference conditioning only. No training or Qwen fallback is allowed."""
import hashlib
import io
import wave

MODEL = 'ai4bharat/IndicF5'
REVISION = 'fb652a96e508091045890dae5bb99fe511facbcf'
SOURCE_REVISION = '13f7c4d627cc10111aea8fe9c0039462cacacdc7'
MAX_AUDIO_BYTES = 2 * 1024 * 1024
# Fixed evaluation sentences per language; the backend's INDICF5_SAMPLES mirrors this order.
SAMPLE_TEXTS = {
    'hi-IN': (
        'नमस्ते, आज आप कैसे हैं?',
        'आपकी बैठक कल है।',
        'मैं आपकी मदद करूँगा।',
    ),
    'ta-IN': (
        'வணக்கம், இன்னைக்கு எப்படி இருக்கீங்க?',
        'உங்க கூட்டம் நாளைக்கு இருக்கு.',
        'நான் உங்களுக்கு உதவி செய்றேன்.',
    ),
    'mr-IN': (
        'नमस्कार, आज तुम्ही कसे आहात?',
        'तुमची बैठक उद्या आहे.',
        'मी तुम्हाला मदत करेन.',
    ),
}
LANGUAGES = tuple(SAMPLE_TEXTS)


def validate_reference(audio, transcript, checksum):
    """Require the exact approved audio/transcript pair, never ASR a replacement label."""
    if not isinstance(transcript, str) or not transcript.strip() or len(transcript) > 2000:
        raise ValueError('Invalid reference transcript')
    if not 44 <= len(audio) <= MAX_AUDIO_BYTES:
        raise ValueError('Invalid reference size')
    if hashlib.sha256(audio).hexdigest() != checksum:
        raise ValueError('Reference checksum mismatch')
    with wave.open(io.BytesIO(audio), 'rb') as wav:
        rate = wav.getframerate()
        frames = wav.getnframes()
        if (wav.getnchannels(), wav.getsampwidth(), rate) != (1, 2, 24000):
            raise ValueError('Reference must be mono PCM16 at 24kHz')
        if not 0.5 <= frames / rate <= 10:
            raise ValueError('Reference must be 0.5 to 10 seconds')
        if len(wav.readframes(frames)) != frames * 2:
            raise ValueError('Truncated reference')


def validate_target(text):
    if not isinstance(text, str) or not text.strip() or len(text) > 500:
        raise ValueError('Invalid synthesis text')
    return text.strip()
