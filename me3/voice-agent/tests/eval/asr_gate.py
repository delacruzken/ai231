"""ASR decision gate: entity recall and WER on a synthesized spoken set.

Renders each utterance with the local Piper voice, adds noise at a fixed SNR, and
decodes with each engine:

- kroko        the app's current streaming Kroko config (no hotwords)
- kroko_hot    same engine with a hotword list (BPE pieces via greedy vocab match).
               The list is built from the test entities, so this is an optimistic
               upper bound, not a production setting.
- whisper      sherpa-onnx Whisper base.en (offline, int8 encoder/decoder)

Clean TTS is not real microphone audio. This gate is a first-pass comparison; the
decision still needs real-mic clips before it is final.

    PYTHONPATH=src:tests/eval .venv/bin/python tests/eval/asr_gate.py --whisper-dir /tmp/whisper/sherpa-onnx-whisper-base.en
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import numpy as np

from me3.config import ROOT, load_config
from me3.speech.paths import asr_paths, tts_paths

# (text, entity terms that must be recovered; lowercase, spaces removed when compared)
UTTERANCES: list[tuple[str, list[str]]] = [
    ("What is the most recent stock price of GCash?", ["gcash"]),
    ("Can you tell me the stock price of GCash, a Philippine fintech company?", ["gcash", "fintech"]),
    ("Can you check the current live price of that GCash stock?", ["gcash", "live"]),
    ("What is the most recent stock price of Globe Telecom?", ["globe", "telecom"]),
    ("What is the stock price of Nvidia today?", ["nvidia"]),
    ("What is the latest stock price of Microsoft?", ["microsoft"]),
    ("Tell me about Mynt, the company behind GCash.", ["mynt", "gcash"]),
    ("Who is the CEO of Tesla?", ["tesla"]),
    ("What is the weather in Quezon City today?", ["quezon"]),
    ("Set a timer for five minutes.", ["timer", "five"]),
    ("Save a note about groceries.", ["note", "groceries"]),
    ("Build a landing page for my portfolio.", ["landing", "portfolio"]),
]

HOTWORD_TERMS = ["GCASH", "Mynt", "fintech", "Globe", "Telecom", "Nvidia", "Microsoft", "Tesla", "Quezon", "live"]
SNR_DB = 15.0


def _squash(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch.isalnum())


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def wer(ref: str, hyp: str) -> float:
    r, h = _words(ref), _words(hyp)
    d = list(range(len(h) + 1))
    for i, rw in enumerate(r, 1):
        prev, d[0] = d[0], i
        for j, hw in enumerate(h, 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (rw != hw))
            prev, d[j] = d[j], cur
    return d[len(h)] / max(1, len(r))


def entity_recall(terms: list[str], hyp: str) -> float:
    squashed = _squash(hyp)
    return sum(_squash(t) in squashed for t in terms) / len(terms)


def render(voice: object, sr_tts: int, text: str, *, noisy: bool, seed: int) -> np.ndarray:
    chunks = [ch.audio_float_array for ch in voice.synthesize(text)]  # type: ignore[attr-defined]
    a = np.concatenate(chunks).astype(np.float32)
    n = int(len(a) * 16000 / sr_tts)
    a = np.interp(np.linspace(0, len(a) - 1, n), np.arange(len(a)), a).astype(np.float32)
    if noisy:
        rng = np.random.default_rng(seed)
        rms = float(np.sqrt(np.mean(a**2)) + 1e-9)
        noise = rng.standard_normal(len(a)).astype(np.float32)
        noise *= rms / (10 ** (SNR_DB / 20)) / (float(np.sqrt(np.mean(noise**2))) + 1e-9)
        a = a + noise
    return a


def make_kroko(hotwords_file: str | None = None, score: float = 2.0) -> Callable[[np.ndarray], str]:
    import sherpa_onnx

    cfg = load_config()
    ap = asr_paths(cfg)
    kw = dict(
        tokens=str(ap["tokens"]), encoder=str(ap["encoder"]), decoder=str(ap["decoder"]), joiner=str(ap["joiner"]),
        num_threads=2, sample_rate=16000, enable_endpoint_detection=True,
        rule1_min_trailing_silence=2.8, rule2_min_trailing_silence=1.8, rule3_min_utterance_length=20.0,
        decoding_method="modified_beam_search", max_active_paths=4, provider="cpu",
    )
    if hotwords_file:
        kw.update(hotwords_file=hotwords_file, hotwords_score=score)
    rec = sherpa_onnx.OnlineRecognizer.from_transducer(**kw)

    def decode(audio: np.ndarray) -> str:
        s = rec.create_stream()
        for i in range(0, len(audio), 1600):
            s.accept_waveform(16000, audio[i : i + 1600])
            while rec.is_ready(s):
                rec.decode_stream(s)
        s.accept_waveform(16000, np.zeros(int(16000 * 1.5), dtype=np.float32))
        s.input_finished()
        while rec.is_ready(s):
            rec.decode_stream(s)
        return (rec.get_result_all(s).text or "").strip()

    return decode


def make_hotword_file(path: Path, tokens_path: Path, terms: list[str], score: float) -> int:
    """Greedy longest-match BPE segmentation against tokens.txt. Returns lines written."""
    vocab = {ln.rstrip("\n").rsplit(" ", 1)[0] for ln in tokens_path.read_text(encoding="utf-8").splitlines() if ln.strip()}

    def seg(word: str) -> list[str] | None:
        out, s, first = [], word, True
        while s:
            for L in range(len(s), 0, -1):
                cand = ("▁" + s[:L]) if first else s[:L]
                if cand in vocab:
                    out.append(cand)
                    s = s[L:]
                    first = False
                    break
            else:
                return None  # a character with no vocab piece: skip this hotword
        return out

    lines = []
    for t in terms:
        pieces = seg(t)
        if pieces:
            lines.append(" ".join(pieces) + f" :{score}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(lines)


def make_whisper(model_dir: Path) -> Callable[[np.ndarray], str]:
    import sherpa_onnx

    rec = sherpa_onnx.OfflineRecognizer.from_whisper(
        encoder=str(next(model_dir.glob("*-encoder.int8.onnx"))),
        decoder=str(next(model_dir.glob("*-decoder.int8.onnx"))),
        tokens=str(next(model_dir.glob("*-tokens.txt"))),
        language="en",
        task="transcribe",
        num_threads=2,
    )

    def decode(audio: np.ndarray) -> str:
        s = rec.create_stream()
        s.accept_waveform(16000, audio)
        rec.decode_stream(s)
        return (s.result.text or "").strip()

    return decode


def evaluate(name: str, decode: Callable[[np.ndarray], str], audio: dict[tuple[str, bool], np.ndarray]) -> dict:
    rows = []
    for (text, terms), noisy in [((t, e), n) for (t, e) in UTTERANCES for n in (False, True)]:
        a = audio[(text, noisy)]
        t0 = time.monotonic()
        hyp = decode(a)
        rows.append({
            "text": text, "noisy": noisy, "hyp": hyp,
            "entity_recall": entity_recall(terms, hyp), "wer": wer(text, hyp),
            "seconds": round(time.monotonic() - t0, 3), "audio_seconds": round(len(a) / 16000, 2),
        })
    summary = {
        "engine": name,
        "entity_recall_clean": round(statistics.mean(r["entity_recall"] for r in rows if not r["noisy"]), 3),
        "entity_recall_noisy": round(statistics.mean(r["entity_recall"] for r in rows if r["noisy"]), 3),
        "wer_clean": round(statistics.mean(r["wer"] for r in rows if not r["noisy"]), 3),
        "wer_noisy": round(statistics.mean(r["wer"] for r in rows if r["noisy"]), 3),
        "median_rtf": round(statistics.median(r["seconds"] / r["audio_seconds"] for r in rows), 3),
    }
    print(json.dumps(summary), flush=True)
    return {"summary": summary, "rows": rows}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--whisper-dir", default="/tmp/whisper/sherpa-onnx-whisper-base.en")
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    import tempfile

    from piper import PiperVoice

    cfg = load_config()
    tp = tts_paths(cfg)
    voice_path = next(p for p in (ROOT / "models" / "vits-piper-en_US-lessac-medium").glob("*.onnx") if not p.name.endswith(".json"))
    voice = PiperVoice.load(str(voice_path))
    sr_tts = voice.config.sample_rate
    audio = {}
    for i, (text, _) in enumerate(UTTERANCES):
        audio[(text, False)] = render(voice, sr_tts, text, noisy=False, seed=i)
        audio[(text, True)] = render(voice, sr_tts, text, noisy=True, seed=i)
    _ = tp

    results = {}
    results["kroko"] = evaluate("kroko", make_kroko(), audio)
    with tempfile.TemporaryDirectory() as tmp:
        tokens = asr_paths(cfg)["tokens"]
        hf = Path(tmp) / "hot.txt"
        written = make_hotword_file(hf, Path(tokens), HOTWORD_TERMS, score=4.0)
        print(json.dumps({"hotwords_written": written, "of": len(HOTWORD_TERMS)}), flush=True)
        results["kroko_hot"] = evaluate("kroko_hot", make_kroko(str(hf), 4.0), audio)
    whisper_dir = Path(args.whisper_dir)
    if whisper_dir.is_dir():
        results["whisper"] = evaluate("whisper_base_en_int8", make_whisper(whisper_dir), audio)

    out = Path(args.out) if args.out else ROOT / "artifacts" / "evals" / f"asr_gate_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"generated_at": datetime.now(timezone.utc).isoformat(), "snr_db": SNR_DB,
                               "engines": {k: v["summary"] for k, v in results.items()}, "detail": results}, indent=2), encoding="utf-8")
    print("WROTE", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
