"""Tests unitaires pour core.py — TICKET-02."""

import os
import threading
import wave
from unittest.mock import Mock

import numpy as np
import pytest

import core


class TestResolveLanguage:
    def test_auto_converts_to_none(self):
        assert core._resolve_language("auto") is None

    def test_fr_left_unchanged(self):
        assert core._resolve_language("fr") == "fr"

    def test_en_left_unchanged(self):
        assert core._resolve_language("en") == "en"


class TestReplacements:
    def test_ignores_case_and_keeps_punctuation(self):
        assert core.apply_replacements("Ouvre Révo  haute.", {"révo haute": "rev0auth"}) == "Ouvre rev0auth."

    def test_leaves_longer_words_alone(self):
        assert core.apply_replacements("les haies", {"haie": "X"}) == "les haies"

    def test_applied_to_transcription(self):
        t = core.Transcriber("tiny", replacements={"révo haute": "rev0auth"})
        t._model = Mock()
        t._model.transcribe.return_value = ([Mock(text=" révo"), Mock(text=" haute ")], None)
        assert t.transcribe("fake.wav") == "rev0auth"


class TestRecorderStop:
    def test_stop_without_active_recording_returns_none(self):
        rec = core.Recorder()
        assert rec.stop() is None

    def test_stop_with_no_frames_returns_none(self):
        rec = core.Recorder()
        rec._recording = True
        rec._frames = []
        assert rec.stop() is None

    def test_stop_writes_wav_from_fake_frames(self):
        rec = core.Recorder(samplerate=16000, channels=1)
        rec._recording = True
        rec._frames = [
            np.zeros((100, 1), dtype="int16"),
            np.ones((50, 1), dtype="int16"),
        ]

        wav_path = rec.stop()
        try:
            assert wav_path is not None
            assert os.path.exists(wav_path)
            with wave.open(wav_path, "rb") as wf:
                assert wf.getnchannels() == 1
                assert wf.getsampwidth() == 2
                assert wf.getframerate() == 16000
                assert wf.getnframes() == 150
        finally:
            os.unlink(wav_path)

    def test_stop_resets_recording_state(self):
        rec = core.Recorder()
        rec._recording = True
        rec._frames = [np.zeros((10, 1), dtype="int16")]
        wav_path = rec.stop()
        try:
            assert rec.is_recording is False
        finally:
            if wav_path:
                os.unlink(wav_path)


class TestRecorderStart:
    def test_start_sets_recording_and_starts_stream(self, monkeypatch):
        import sounddevice as sd

        fake_stream = Mock()
        fake_input_stream = Mock(return_value=fake_stream)
        monkeypatch.setattr(sd, "InputStream", fake_input_stream)

        rec = core.Recorder()
        rec.start()

        assert rec.is_recording is True
        fake_input_stream.assert_called_once()
        fake_stream.start.assert_called_once()

    def test_start_is_noop_if_already_recording(self, monkeypatch):
        import sounddevice as sd

        fake_input_stream = Mock()
        monkeypatch.setattr(sd, "InputStream", fake_input_stream)

        rec = core.Recorder()
        rec._recording = True
        rec.start()

        fake_input_stream.assert_not_called()

    def test_start_resets_state_when_stream_fails(self, monkeypatch):
        import sounddevice as sd

        monkeypatch.setattr(sd, "InputStream", Mock(side_effect=OSError("pas de micro")))

        rec = core.Recorder()

        assert rec.start() is False
        assert rec.is_recording is False

    def test_stop_during_opening_closes_the_stream(self, monkeypatch):
        import sounddevice as sd

        opening, release, stream = threading.Event(), threading.Event(), Mock()

        def slow_open(**kwargs):
            opening.set()
            release.wait(2)
            return stream

        monkeypatch.setattr(sd, "InputStream", slow_open)
        rec = core.Recorder()
        starter = threading.Thread(target=rec.start)
        stopper = threading.Thread(target=rec.stop)
        starter.start()
        assert opening.wait(2)
        stopper.start()
        stopper.join(0.1)
        release.set()
        starter.join(2)
        stopper.join(2)

        stream.close.assert_called_once()
        assert rec.is_recording is False

    def test_callback_appends_frames_only_while_recording(self, monkeypatch):
        import sounddevice as sd

        captured = {}

        def fake_input_stream(**kwargs):
            captured["callback"] = kwargs["callback"]
            return Mock()

        monkeypatch.setattr(sd, "InputStream", Mock(side_effect=fake_input_stream))

        rec = core.Recorder()
        rec.start()
        callback = captured["callback"]
        frame = np.zeros((10, 1), dtype="int16")

        callback(frame, 10, None, None)
        assert len(rec._frames) == 1

        rec._recording = False
        callback(frame, 10, None, None)
        assert len(rec._frames) == 1  # rien ajouté une fois l'enregistrement arrêté


class TestRecorderAbort:
    def test_abort_resets_recording_without_writing_wav(self):
        rec = core.Recorder()
        rec._recording = True
        rec._frames = [np.zeros((10, 1), dtype="int16")]
        rec.abort()
        assert rec.is_recording is False

    def test_abort_when_not_recording_is_a_noop(self):
        rec = core.Recorder()
        rec.abort()
        assert rec.is_recording is False


class TestTranscriberLoad:
    def test_load_instantiates_model_cpu_int8(self, monkeypatch):
        import faster_whisper

        fake_model = Mock()
        fake_whisper_model = Mock(return_value=fake_model)
        monkeypatch.setattr(faster_whisper, "WhisperModel", fake_whisper_model)

        t = core.Transcriber(model_size="small", language="fr")
        t.load()

        fake_whisper_model.assert_called_once_with(
            "small", local_files_only=True, device="cpu", compute_type="int8"
        )
        assert t.is_loaded is True

    def test_load_downloads_model_when_not_on_disk(self, monkeypatch):
        import faster_whisper

        model = Mock()
        fake_whisper_model = Mock(side_effect=[FileNotFoundError("absent"), model])
        monkeypatch.setattr(faster_whisper, "WhisperModel", fake_whisper_model)

        t = core.Transcriber(model_size="small")
        t.load()

        assert t._model is model
        assert "local_files_only" not in fake_whisper_model.call_args.kwargs

    def test_load_is_idempotent(self, monkeypatch):
        import faster_whisper

        fake_whisper_model = Mock(return_value=Mock())
        monkeypatch.setattr(faster_whisper, "WhisperModel", fake_whisper_model)

        t = core.Transcriber(model_size="small", language="fr")
        t.load()
        t.load()

        fake_whisper_model.assert_called_once()


class TestTranscriber:
    def test_not_loaded_by_default(self):
        t = core.Transcriber(model_size="tiny", language="fr")
        assert t.is_loaded is False

    def test_transcribe_uses_resolved_language_and_joins_segments(self):
        t = core.Transcriber(model_size="tiny", language="auto")
        fake_model = Mock()
        fake_model.transcribe.return_value = (
            [Mock(text=" bonjour "), Mock(text="le monde ")],
            None,
        )
        t._model = fake_model

        result = t.transcribe("fake.wav")

        assert result == "bonjour le monde"
        fake_model.transcribe.assert_called_once_with(
            "fake.wav", language=None, beam_size=5, vad_filter=True, initial_prompt=None
        )

    def test_transcribe_passes_through_explicit_language(self):
        t = core.Transcriber(model_size="tiny", language="fr")
        fake_model = Mock()
        fake_model.transcribe.return_value = ([], None)
        t._model = fake_model

        t.transcribe("fake.wav")

        fake_model.transcribe.assert_called_once_with(
            "fake.wav", language="fr", beam_size=5, vad_filter=True, initial_prompt=None
        )

    def test_transcribe_passes_vocabulary_as_initial_prompt(self):
        t = core.Transcriber(model_size="tiny", language="fr", vocabulary="Docker, Caddy")
        t._model = Mock()
        t._model.transcribe.return_value = ([], None)

        t.transcribe("fake.wav")

        assert t._model.transcribe.call_args.kwargs["initial_prompt"] == "Docker, Caddy"

    def test_transcribe_loads_model_lazily_if_not_loaded(self):
        t = core.Transcriber(model_size="tiny", language="fr")
        loaded = Mock()
        loaded.transcribe.return_value = ([], None)

        def fake_load():
            t._model = loaded

        t.load = fake_load
        t.transcribe("fake.wav")

        assert t._model is loaded
        loaded.transcribe.assert_called_once()
