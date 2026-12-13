import asyncio
import base64
import hashlib
import importlib.metadata
from concurrent.futures import ThreadPoolExecutor
from collections import deque
from contextlib import nullcontext
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import wave

BASE_DIR = Path(__file__).resolve().parent
CACHE_DIR = BASE_DIR / ".cache"
HF_CACHE = CACHE_DIR / "huggingface"
HUB_CACHE = HF_CACHE / "hub"
TEMP_DIR = CACHE_DIR / "tmp"
EMBEDDINGS_DIR = BASE_DIR / "voices" / "embeddings"
for variable, path in {
    "HF_HOME": HF_CACHE,
    "HF_HUB_CACHE": HUB_CACHE,
    "HUGGINGFACE_HUB_CACHE": HUB_CACHE,
    "HF_ASSETS_CACHE": HF_CACHE / "assets",
    "HF_XET_CACHE": HF_CACHE / "xet",
    "TORCH_HOME": CACHE_DIR / "torch",
    "TORCH_EXTENSIONS_DIR": CACHE_DIR / "torch" / "extensions",
    "TORCHINDUCTOR_CACHE_DIR": CACHE_DIR / "torch" / "inductor",
    "TRITON_CACHE_DIR": CACHE_DIR / "torch" / "triton",
    "NUMBA_CACHE_DIR": CACHE_DIR / "numba",
    "CUDA_CACHE_PATH": CACHE_DIR / "cuda",
    "MPLCONFIGDIR": CACHE_DIR / "matplotlib",
    "XDG_CACHE_HOME": CACHE_DIR,
    "TEMP": TEMP_DIR,
    "TMP": TEMP_DIR,
    "TMPDIR": TEMP_DIR,
}.items():
    os.environ[variable] = str(path)
TEMP_DIR.mkdir(parents=True, exist_ok=True)
sys.dont_write_bytecode = True

DEFAULT_PERSONA = "alfred"
PERSONA_VOICES = {
    "alfred": ("bm_george", 0.98, 0.35),
    "jarvis": ("bm_lewis", 1.08, 0.40),
    "baymax": ("am_michael", 0.88, 0.25),
    "peni": ("af_sarah", 1.15, 0.65),
}
REFERENCE_FILES = {key: BASE_DIR / "voices" / f"{key}.wav" for key in PERSONA_VOICES}
PERSONA_ALIASES = {"orion": "alfred", "mentor": "alfred"}
PERSONA_NAMES = "|".join((*PERSONA_VOICES, *PERSONA_ALIASES))
PERSONA_COMMAND = re.compile(
    rf"(?:switch\s+(?:voice\s+)?to\s+|persona\s+|activate\s+)?({PERSONA_NAMES})[.!?]*",
    re.IGNORECASE,
)


def normalize_persona(value):
    if isinstance(value, str):
        key = value.strip().lower()
        key = PERSONA_ALIASES.get(key, key)
        if key in PERSONA_VOICES:
            return key
    return None


def persona_command(text):
    match = PERSONA_COMMAND.fullmatch(text.strip())
    return normalize_persona(match[1]) if match else None


class VoiceEngine:
    def __init__(self):
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="orion-tts")
        self.conditions = {}
        self.model = None
        self.torch = None
        self.kokoro = None
        self.started = False
        self.device = None
        self.use_autocast = False
        self.model_dir = None
        self.min_free = max(1024, int(os.environ.get("ORION_TTS_MIN_FREE_MIB", "3584"))) * 1024**2

    async def warmup(self):
        await asyncio.get_running_loop().run_in_executor(self.worker, self._warmup)

    @staticmethod
    def check_references():
        valid = {}
        for key, path in REFERENCE_FILES.items():
            try:
                with wave.open(str(path), "rb") as ref:
                    if (ref.getframerate(), ref.getnchannels(), ref.getsampwidth()) != (24000, 1, 2):
                        raise ValueError("expected 24 kHz mono 16-bit PCM")
                    frames = ref.readframes(ref.getnframes())
                    expected = ref.getnframes() * ref.getsampwidth() * ref.getnchannels()
                    if not frames or len(frames) != expected:
                        raise ValueError("empty or truncated PCM")
                    print(f"[Voice] {key}: {ref.getframerate()} Hz, "
                          f"{ref.getnframes() / ref.getframerate():.2f}s", flush=True)
                valid[key] = path
            except (OSError, EOFError, ValueError, wave.Error) as exc:
                print(f"[Voice] {key}: {exc}", flush=True)
        return valid

    def _warmup(self):
        if self.started:
            return
        self.started = True
        self.references = self.check_references()
        try:
            if not self.references:
                raise RuntimeError("no usable persona reference clips")
            # Perth 1.x needs pkg_resources from the workspace compatibility layer.
            for folder in ("packages", "cuda", "compat"):
                path = str(BASE_DIR / ".venv_voice" / folder)
                if Path(path).is_dir() and path not in sys.path:
                    sys.path.insert(0, path)
            import torch
            from chatterbox.tts_turbo import REPO_ID, ChatterboxTurboTTS, Conditionals
            from huggingface_hub import snapshot_download
            from huggingface_hub.errors import LocalEntryNotFoundError

            self.torch = torch
            self.tts_class = ChatterboxTurboTTS
            self.condition_class = Conditionals
            self.package_version = importlib.metadata.version("chatterbox-tts")
            torch.set_num_threads(max(1, int(os.environ.get("ORION_TTS_CPU_THREADS", "8"))))
            checkpoint = os.environ.get("ORION_CHATTERBOX_DIR")
            if checkpoint:
                self.model_dir = Path(checkpoint).resolve()
                if not self.model_dir.is_relative_to(BASE_DIR):
                    raise ValueError("ORION_CHATTERBOX_DIR must be inside Orion's workspace")
            else:
                options = {
                    "repo_id": REPO_ID,
                    "cache_dir": HUB_CACHE,
                    "allow_patterns": ["*.safetensors", "*.json", "*.txt", "*.pt", "*.model"],
                }
                try:
                    self.model_dir = Path(snapshot_download(**options, local_files_only=True))
                    required = ("ve.safetensors", "t3_turbo_v1.safetensors",
                                "s3gen_meanflow.safetensors", "tokenizer.json")
                    if any(not (self.model_dir / name).is_file() for name in required):
                        raise FileNotFoundError("incomplete Chatterbox snapshot")
                except (FileNotFoundError, LocalEntryNotFoundError):
                    self.model_dir = Path(snapshot_download(**options))

            device = self._preferred_device()
            if device == "cuda":
                try:
                    self._load_chatterbox(device)
                    return
                except Exception as exc:
                    print(f"[Voice] Chatterbox CUDA startup failed. Retrying on CPU. {exc}", flush=True)
                self._release_model()
            self._load_chatterbox("cpu")
        except Exception as exc:
            print(f"[Voice] Chatterbox startup failed. Using Kokoro. {type(exc).__name__}: {exc}", flush=True)
            self._release_model()

    def _preferred_device(self):
        if os.environ.get("ORION_TTS_DEVICE") == "cpu":
            return "cpu"
        try:
            free = subprocess.check_output(
                ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                text=True, timeout=3, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).split()
        except (OSError, subprocess.SubprocessError):
            free = []
        if len(free) == 1 and free[0].isdigit() and int(free[0]) * 1024**2 < self.min_free:
            print(f"[Voice] {free[0]} MiB free on CUDA. Using Chatterbox on CPU.", flush=True)
            return "cpu"
        if self.torch.cuda.is_available() and self.torch.cuda.mem_get_info()[0] >= self.min_free:
            return "cuda"
        return "cpu"

    def _load_chatterbox(self, device):
        self.model = self.tts_class.from_local(self.model_dir, device)
        self.device = device
        self.use_autocast = device == "cuda"
        EMBEDDINGS_DIR.mkdir(parents=True, exist_ok=True)
        for persona, reference in self.references.items():
            try:
                self.conditions[persona] = self._load_conditioning(persona, reference, device)
            except self.torch.cuda.OutOfMemoryError:
                raise
            except Exception as exc:
                print(f"[Voice] Chatterbox conditioning failed for {persona}: {exc}", flush=True)
        if not self.conditions:
            raise RuntimeError("Chatterbox could not condition any persona")
        self._generate_clone("Ready, sir.", next(iter(self.conditions)))
        print(f"[Voice] Chatterbox Turbo loaded on {device} from {self.model_dir}. "
              f"Conditioning ready for {', '.join(self.conditions)} in {EMBEDDINGS_DIR}.", flush=True)

    def _load_conditioning(self, persona, reference, device):
        version = f"turbo-pcm-v1:{self.package_version}:{self.model_dir}"
        digest = hashlib.sha256(version.encode() + reference.read_bytes()).hexdigest()[:20]
        path = EMBEDDINGS_DIR / f"{persona}-{digest}.pt"
        if path.is_file():
            try:
                return self.condition_class.load(path, map_location="cpu").to(device)
            except self.torch.cuda.OutOfMemoryError:
                raise
            except Exception as exc:
                print(f"[Voice] Rebuilding {path.name}: {exc}", flush=True)

        with self.torch.inference_mode(), tempfile.TemporaryDirectory(dir=TEMP_DIR) as work:
            with wave.open(str(reference), "rb") as source:
                if source.getnframes() <= 5 * source.getframerate():
                    # Turbo requires over five seconds. Repeat short audio only for conditioning.
                    conditioned = Path(work) / reference.name
                    frames = source.readframes(source.getnframes())
                    silence = bytes(2400 * source.getsampwidth())
                    copies = 1 + (5 * source.getframerate()) // source.getnframes()
                    with wave.open(str(conditioned), "wb") as wav:
                        wav.setparams(source.getparams())
                        wav.writeframes(silence.join([frames] * copies))
                else:
                    conditioned = reference
            # Turbo's optional loudness gain can promote PCM to float64.
            self.model.prepare_conditionals(str(conditioned), exaggeration=0, norm_loudness=False)
            condition = self.model.conds
            # Write beside the destination so the file inherits the embeddings directory ACL.
            with tempfile.NamedTemporaryFile(dir=EMBEDDINGS_DIR, suffix=".tmp", delete=False) as file:
                temp_path = Path(file.name)
            try:
                condition.to("cpu").save(temp_path)
                temp_path.replace(path)
            finally:
                temp_path.unlink(missing_ok=True)
            return condition.to(device)

    def _release_model(self):
        self.conditions.clear()
        self.model = None
        self.device = None
        if self.torch is not None and self.torch.cuda.is_initialized():
            self.torch.cuda.empty_cache()

    def status(self):
        return {
            "engine": "Chatterbox Turbo" if self.model and self.conditions else "Kokoro",
            "device": self.device or "cpu",
            "model_dir": str(self.model_dir) if self.model else None,
            "personas": list(self.conditions),
        }

    async def synthesize(self, text, persona):
        clean = re.sub(r"^\[.*?\]:\s*", "", text).strip()
        clean = re.sub(r"[*_#\x60\[\]]", "", clean).strip()
        if clean:
            return await asyncio.get_running_loop().run_in_executor(
                self.worker, self._synthesize, clean, persona
            )
        return {"audio": None, "engine": "Windows speech"}

    async def stream(self, text, persona):
        text = re.sub(r"^\[.*?\]:\s*", "", text).strip()
        for sentence in re.split(r"(?<=[.!?])\s+", text):
            if sentence:
                yield sentence, await self.synthesize(sentence, persona)

    def _generate_clone(self, text, persona):
        if self.device == "cuda" and self.torch.cuda.mem_get_info()[0] < 1024**3:
            raise RuntimeError("free CUDA memory is below 1 GiB")
        self.model.conds = self.conditions[persona]
        try:
            samples = self._generate_samples(text)
        except self.torch.cuda.OutOfMemoryError:
            raise
        except Exception as exc:
            if not self.use_autocast:
                raise
            print(f"[Voice] CUDA float16 failed. Retrying in float32. {exc}", flush=True)
            self.use_autocast = False
            samples = self._generate_samples(text)
        return {
            "audio": self._wave_payload(samples.flatten().cpu().numpy(), self.model.sr),
            "engine": "Chatterbox Turbo",
            "device": self.device,
        }

    def _generate_samples(self, text):
        amp = self.torch.amp.autocast("cuda", dtype=self.torch.float16) if self.use_autocast else nullcontext()
        with self.torch.inference_mode(), amp:
            samples = self.model.generate(text, cfg_weight=0.0)
        if not self.torch.isfinite(samples).all():
            raise RuntimeError("Chatterbox generated non-finite audio")
        return samples

    def _synthesize(self, text, persona):
        if not self.started:
            self._warmup()
        if self.model is not None and persona in self.conditions:
            try:
                return self._generate_clone(text, persona)
            except Exception as exc:
                print(f"[Voice] Chatterbox {self.device} synthesis failed for {persona}: {exc}", flush=True)
            if self.device == "cuda":
                self._release_model()
                try:
                    self._load_chatterbox("cpu")
                    return self._generate_clone(text, persona)
                except Exception as exc:
                    print(f"[Voice] Chatterbox CPU retry failed for {persona}: {exc}", flush=True)

        print(f"[Voice] Falling back to Kokoro for {persona}.", flush=True)
        try:
            voice, speed, _ = PERSONA_VOICES[persona]
            if self.kokoro is None:
                from kokoro_onnx import Kokoro
                from onnxruntime import InferenceSession

                session = InferenceSession(
                    str(BASE_DIR / "kokoro-v0_19.onnx"), providers=["CPUExecutionProvider"]
                )
                self.kokoro = Kokoro.from_session(session, str(BASE_DIR / "voices.bin"))
            samples, rate = self.kokoro.create(text, voice=voice, speed=speed, lang="en-us")
            return {"audio": self._wave_payload(samples, rate), "engine": "Kokoro", "device": "cpu"}
        except Exception as exc:
            print(f"[Voice] Kokoro synthesis failed. {exc}", flush=True)
            return {"audio": None, "engine": "Windows speech"}

    @staticmethod
    def _wave_payload(samples, rate):
        import numpy as np

        output = io.BytesIO()
        with wave.open(output, "wb") as wav:
            wav.setparams((1, 2, rate, 0, "NONE", "not compressed"))
            wav.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
        return base64.b64encode(output.getvalue()).decode("ascii")


SAMPLE_RATE = 16000
CHANNELS = 1
SILENCE_THRESHOLD = 0.008
WAKE_SILENCE_LIMIT = 0.80
ACTIVE_SILENCE_LIMIT = 1.00
MAX_RECORD_SECONDS = 12.0
STANDBY_WORDS = ["standby", "stand by", "go to sleep", "rest", "dismiss"]
SHUTDOWN_WORDS = ["shutdown", "shut down", "terminate voice", "exit voice"]


PHONETIC_FIXES = {
    r"\bo'ryan\b": "Orion",
    r"\borian\b": "Orion",
    r"\boryan\b": "Orion",
    r"\ba ryan\b": "Orion",
    r"\boh ryan\b": "Orion",
    r"\bbay max\b": "Baymax",
    r"\bbemax\b": "Baymax",
    r"\bpay max\b": "Baymax",
    r"\bjar vis\b": "Jarvis",
    r"\bpenny\b": "Peni",
    r"\bsink swarm\b": "sync swarm",
    r"\bsing swarm\b": "sync swarm",
    r"\bon tology\b": "ontology",
    r"\bdaulr\b": "fault",
    r"\bdault\b": "fault",
}

def correct_phonetic_mishearings(text: str) -> str:
    corrected = text
    for pattern, replacement in PHONETIC_FIXES.items():
        corrected = re.sub(pattern, replacement, corrected, flags=re.IGNORECASE)
    return corrected.strip()


def record_audio_dynamic(silence_limit: float, speaking: threading.Event) -> tuple[str, float]:
    chunk_duration = 0.08
    max_speech_chunks = int(MAX_RECORD_SECONDS / chunk_duration)
    silence_chunks_needed = max(3, int(silence_limit / chunk_duration))

    # Keep 0.4s rolling pre-roll so the first syllable ("Orion") isn't cut off
    pre_roll = deque(maxlen=5)
    recorded_frames = []
    silent_chunks = 0
    speaking_started = False
    peak_rms = 0.0

    try:
        rate = microphone_sample_rate()
        chunk_samples = int(rate * chunk_duration)
        with sd.InputStream(samplerate=rate, channels=CHANNELS, dtype="float32") as stream:
            # Wait up to 4 seconds for voice onset before refreshing loop status
            for _ in range(int(4.0 / chunk_duration)):
                if speaking.is_set():
                    return "", peak_rms
                frame, _ = stream.read(chunk_samples)
                rms = float(np.sqrt(np.mean(frame ** 2)))
                pre_roll.append(frame.copy())
                if rms > peak_rms:
                    peak_rms = rms

                if rms > SILENCE_THRESHOLD:
                    speaking_started = True
                    recorded_frames.extend(pre_roll)
                    break

            if not speaking_started:
                return "", peak_rms

            # Speech active: record until silence_limit is reached or MAX_RECORD_SECONDS
            for _ in range(max_speech_chunks):
                if speaking.is_set():
                    return "", peak_rms
                frame, _ = stream.read(chunk_samples)
                recorded_frames.append(frame.copy())
                rms = float(np.sqrt(np.mean(frame ** 2)))
                if rms > peak_rms:
                    peak_rms = rms

                if rms > SILENCE_THRESHOLD:
                    silent_chunks = 0
                else:
                    silent_chunks += 1
                    if silent_chunks >= silence_chunks_needed:
                        break

        audio_data = np.concatenate(recorded_frames, axis=0).flatten()

        if rate != SAMPLE_RATE:
            from scipy.signal import resample_poly

            audio_data = resample_poly(audio_data, SAMPLE_RATE, rate)
        if speaking.is_set():
            return "", peak_rms

        # Transcribe audio in memory.
        segments, _ = whisper_model.transcribe(
            audio_data, beam_size=1, language="en", vad_filter=True
        )
        raw_text = " ".join(seg.text for seg in segments).strip()

        if not raw_text:
            return "", peak_rms

        return correct_phonetic_mishearings(raw_text), peak_rms

    except Exception as e:
        print(f"\n[Mic Hardware Error]: {e}", flush=True)
        raise


def microphone_sample_rate():
    try:
        sd.check_input_settings(samplerate=SAMPLE_RATE, channels=CHANNELS, dtype="float32")
        return SAMPLE_RATE
    except sd.PortAudioError:
        return int(sd.query_devices(kind="input")["default_samplerate"])


def check_microphone():
    rate = microphone_sample_rate()
    with sd.InputStream(samplerate=rate, channels=CHANNELS, dtype="float32") as stream:
        stream.read(max(1, rate // 10))
    print(f"[Mic] Ready: {sd.query_devices(kind='input')['name']} ({rate} Hz)", flush=True)


async def receive_audio(state, pending, speaking):
    async for ws in websockets.connect("ws://127.0.0.1:8765", max_size=None):
        state["socket"] = ws
        streaming = False
        print("[Voice] WebSocket connected.", flush=True)
        try:
            async for raw in ws:
                msg = json.loads(raw)
                if msg.get("type") == "persona":
                    state["persona"] = normalize_persona(msg.get("id")) or state["persona"]
                elif msg.get("type") == "tts_status":
                    print(f"[Voice] {msg['engine']} loaded on {msg['device']} "
                          f"from {msg.get('model_dir') or 'local fallback assets'}; "
                          f"cloned personas: {', '.join(msg['personas'])}.", flush=True)
                elif msg.get("type") in {"tts_begin", "tts_speak", "tts_end"}:
                    if msg["type"] != "tts_speak":
                        streaming = msg["type"] == "tts_begin"
                    speaking.set()
                    pending.put_nowait(msg)
        except websockets.ConnectionClosed:
            continue
        finally:
            state["socket"] = None
            if streaming:
                pending.put_nowait({"type": "tts_end"})


async def send_command_to_server(ws, prompt):
    await ws.send(json.dumps({"type": "command", "text": prompt}))


def play_payload(payload, on_start):
    raw = base64.b64decode(payload, validate=True)
    try:
        with wave.open(io.BytesIO(raw), "rb") as wav:
            samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
            sd.play(samples, wav.getframerate())
            on_start()
            sd.wait()
    except sd.PortAudioError:
        import winsound

        on_start()
        winsound.PlaySound(raw, winsound.SND_MEMORY)


def play_reply(msg):
    def on_start():
        started = msg.pop("tts_started_ns", None)
        if started is not None:
            now = time.perf_counter_ns()
            command = msg.get("command_started_ns")
            command_ms = f" command_to_playback_ms={(now - command) / 1e6:.3f}" if command else ""
            print(f"[Voice] TTFA_ms={(now - started) / 1e6:.3f}{command_ms}", flush=True)

    try:
        if msg.get("audio"):
            play_payload(msg["audio"], on_start)
        else:
            import pyttsx3

            engine = pyttsx3.init()
            engine.say(msg["text"])
            engine.connect("started-utterance", lambda name: on_start())
            engine.runAndWait()
            engine.stop()
        print(f"[Speaker] Played {msg.get('persona', 'orion')} via {msg.get('engine', 'TTS')}: {msg['text']}", flush=True)
    except Exception as exc:
        print(f"[Speaker Error] {type(exc).__name__}: {exc}", flush=True)


async def playback_loop(pending, speaking, audio_lock):
    streaming = False
    while True:
        msg = await pending.get()
        try:
            if msg["type"] == "tts_begin":
                streaming = True
            elif msg["type"] == "tts_end":
                streaming = False
                if "generation_ms" in msg:
                    print(f"[Voice] total_generation_ms={msg['generation_ms']:.3f}", flush=True)
            else:
                async with audio_lock:
                    await asyncio.to_thread(play_reply, msg)
        finally:
            pending.task_done()
            if not streaming and pending.empty():
                speaking.clear()


async def run_microphone(state, speaking, audio_lock):
    global whisper_model
    ready = False
    is_active = False
    while True:
        try:
            if not ready:
                async with audio_lock:
                    await asyncio.to_thread(check_microphone)
                whisper_model = await asyncio.to_thread(
                    WhisperModel, "base.en", device="cpu", compute_type="int8", download_root=str(HUB_CACHE)
                )
                ready = True
                print("[Mic] Whisper ready. Say Orion, Alfred, Jarvis, Baymax, or Peni.", flush=True)
            silence = ACTIVE_SILENCE_LIMIT if is_active else WAKE_SILENCE_LIMIT
            async with audio_lock:
                transcript, peak = await asyncio.to_thread(record_audio_dynamic, silence, speaking)
            ws = state["socket"]
            if not transcript or speaking.is_set() or ws is None:
                continue
            print(f"[Mic {peak:.3f}] {transcript}", flush=True)
            lower = transcript.lower()
            if any(re.fullmatch(rf"{word}[.!?]*", lower) for word in SHUTDOWN_WORDS):
                return
            if any(re.fullmatch(rf"{word}[.!?]*", lower) for word in STANDBY_WORDS):
                is_active = False
                continue

            if not is_active and not persona_command(transcript):
                wake = re.match(
                    rf"^(?:(?:hey|hi|hello|yo|ok|okay)\s+)?({PERSONA_NAMES})\b[,.:!?]*\s*",
                    transcript, flags=re.IGNORECASE,
                )
                if not wake:
                    continue
                transcript = transcript[wake.end():].strip()
                # The generic Orion wake word keeps the HUD-selected persona.
                target = normalize_persona(wake[1]) if wake[1].lower() != "orion" else state["persona"]
                if not transcript:
                    transcript = f"activate {target}"
                elif target != state["persona"]:
                    await ws.send(json.dumps({"type": "persona", "id": target}))

            is_active = True
            await send_command_to_server(ws, transcript)
        except Exception as exc:
            print(f"[Mic] {type(exc).__name__}: {exc}", flush=True)
            await asyncio.sleep(1)


async def main():
    state = {"persona": DEFAULT_PERSONA, "socket": None}
    speaking = threading.Event()
    audio_lock = asyncio.Lock()
    pending = asyncio.Queue()
    listener = asyncio.create_task(receive_audio(state, pending, speaking))
    player = asyncio.create_task(playback_loop(pending, speaking, audio_lock))
    try:
        await run_microphone(state, speaking, audio_lock)
    finally:
        listener.cancel()
        player.cancel()
        await asyncio.gather(listener, player, return_exceptions=True)

if __name__ == "__main__":
    if "--check-voices" in sys.argv:
        raise SystemExit(0 if len(VoiceEngine.check_references()) == len(REFERENCE_FILES) else 1)
    import numpy as np
    import sounddevice as sd
    import websockets
    from faster_whisper import WhisperModel

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
