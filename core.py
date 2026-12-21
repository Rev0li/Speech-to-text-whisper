"""core.py — cœur portable : enregistrement micro + transcription Whisper.

Aucune dépendance spécifique à une plateforme (pas de `signal`, pas de
`subprocess` vers des outils Linux). Réutilisable tel quel par une future
entrée Windows (voir TICKET-03).
"""

import logging
import re
import tempfile
import threading
import wave

log = logging.getLogger(__name__)


def _resolve_language(language):
    """Convertit la valeur de config en argument attendu par faster-whisper."""
    return None if language == "auto" else language


def apply_replacements(text, replacements):
    """Corrige les mots mal entendus : {"entendu": "voulu"}, sans tenir compte de la casse."""
    for heard in sorted(replacements, key=len, reverse=True):
        pattern = r"\s+".join(re.escape(w) for w in heard.split())
        if pattern:
            wanted = replacements[heard]
            text = re.sub(rf"(?<!\w){pattern}(?!\w)", lambda _: wanted, text, flags=re.IGNORECASE)
    return text


class Recorder:
    """Capture micro (16 kHz mono int16) vers un fichier WAV temporaire."""

    def __init__(self, samplerate=16000, channels=1):
        self.samplerate = samplerate
        self.channels = channels
        self._recording = False
        self._frames = []
        self._lock = threading.Lock()
        self._stream = None

    @property
    def is_recording(self):
        return self._recording

    def start(self) -> bool:
        """Ouvre le micro. Retourne False s'il est inaccessible."""
        import sounddevice as sd

        def callback(indata, frames, time_info, status):
            if self._recording:
                self._frames.append(indata.copy())

        # Verrou gardé pendant l'ouverture : un stop() immédiat attend le flux
        # au lieu de le laisser ouvert.
        with self._lock:
            if self._recording:
                return True
            self._recording = True
            self._frames = []
            try:
                self._stream = sd.InputStream(
                    samplerate=self.samplerate,
                    channels=self.channels,
                    dtype="int16",
                    callback=callback,
                )
                self._stream.start()
            except Exception as e:
                log.error(f"Microphone inaccessible : {e}")
                self._recording = False
                if self._stream:
                    self._stream.close()
                    self._stream = None
                return False
        return True

    def stop(self):
        """Arrête l'enregistrement et écrit un WAV temporaire.

        Retourne le chemin du WAV, ou None si rien n'était en cours /
        aucune frame n'a été capturée.
        """
        import numpy as np

        with self._lock:
            if not self._recording:
                return None
            self._recording = False
            if self._stream:
                self._stream.stop()
                self._stream.close()
                self._stream = None
            frames = self._frames

        if not frames:
            return None

        audio = np.concatenate(frames, axis=0).flatten()

        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            wav_path = f.name

        with wave.open(wav_path, "wb") as wf:
            wf.setnchannels(self.channels)
            wf.setsampwidth(2)
            wf.setframerate(self.samplerate)
            wf.writeframes(audio.tobytes())

        return wav_path

    def abort(self):
        """Arrête l'enregistrement sans écrire de WAV (fermeture du daemon)."""
        with self._lock:
            self._recording = False

        if self._stream:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None


class Transcriber:
    """Charge un modèle faster-whisper (lazy) et transcrit des WAV en texte."""

    def __init__(self, model_size, language="auto", vocabulary="", replacements=None):
        self.model_size = model_size
        self.language = language
        self.vocabulary = vocabulary
        self.replacements = replacements or {}
        self._model = None

    @property
    def is_loaded(self):
        return self._model is not None

    def load(self):
        if self._model is not None:
            return
        from faster_whisper import WhisperModel

        log.info(f"Chargement du modèle Whisper '{self.model_size}'...")
        options = {"device": "cpu", "compute_type": "int8"}
        try:
            # Modèle déjà sur le disque : aucun accès réseau.
            self._model = WhisperModel(self.model_size, local_files_only=True, **options)
        except Exception:
            log.info("Modèle absent du disque, téléchargement...")
            self._model = WhisperModel(self.model_size, **options)
        log.info("Modèle chargé.")

    def transcribe(self, wav_path) -> str:
        """Transcrit un fichier WAV. Charge le modèle si besoin (lazy)."""
        if self._model is None:
            self.load()

        segments, _ = self._model.transcribe(
            wav_path,
            language=_resolve_language(self.language),
            beam_size=5,
            vad_filter=True,
            initial_prompt=self.vocabulary or None,
        )
        text = " ".join(s.text.strip() for s in segments).strip()
        return apply_replacements(text, self.replacements)
