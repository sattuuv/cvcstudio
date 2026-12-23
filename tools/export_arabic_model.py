"""Build the Arabic speech-model files ClipVault Studio downloads, and try them on real recordings.

Only whoever publishes the Arabic model runs this, once. People using
ClipVault Studio never see it: the app just downloads the finished archive.

  1. Make the model files (a separate Python with NVIDIA's NeMo toolkit;
     Linux or Google Colab is easiest):
       pip install "nemo_toolkit[asr]" onnx onnxruntime
       python tools/export_arabic_model.py export
     Writes sherpa-onnx-nemo-fastconformer-ar-int8/ plus the .tar.bz2
     archive next to it, and prints the archive's SHA-256 so the upload
     can be checked against what was built.

  2. Try the result on Arabic videos or audio (ClipVault Studio's own
     Python, with ffmpeg):
       python tools/export_arabic_model.py try sherpa-onnx-nemo-fastconformer-ar-int8 news.mp4 vlog.mp4 ...
     Prints what it heard, word by word with times, to judge by eye.

The export follows the sherpa-onnx project's recipe for this family of
NVIDIA models (scripts/nemo/fast-conformer-hybrid-transducer-ctc in
github.com/k2-fsa/sherpa-onnx, Apache 2.0). Only the transducer half is
kept, the same kind ClipVault Studio already uses for English.

The model is NVIDIA's stt_ar_fastconformer_hybrid_large_pc_v1.0 (Arabic
with punctuation, no vowel marks), CC-BY-4.0: sharing and commercial use
are allowed with credit to NVIDIA, which the README inside the archive
gives. That credit must stay in the archive.
"""
import argparse
import hashlib
import shutil
import sys
import tarfile
import tempfile
import time
from pathlib import Path

SOURCE = "nvidia/stt_ar_fastconformer_hybrid_large_pc_v1.0"
NAME = "sherpa-onnx-nemo-fastconformer-ar-int8"
PARTS = ("encoder", "decoder", "joiner")
# Files a finished export folder contains; used to tell a previous export
# (safe to replace) apart from a folder with somebody's other work in it.
EXPORT_FILES = {"tokens.txt", "README.md"} | {f"{part}.int8.onnx" for part in PARTS}

CREDIT = f"""---
license: cc-by-4.0
language:
- ar
base_model: {SOURCE}
pipeline_tag: automatic-speech-recognition
tags:
- sherpa-onnx
- nemo
---

# Arabic speech model for ClipVault Studio

Converted for sherpa-onnx from NVIDIA's **{SOURCE}**
(https://huggingface.co/{SOURCE}), released by NVIDIA under the
Creative Commons Attribution 4.0 licence (CC-BY-4.0, https://creativecommons.org/licenses/by/4.0/).

Changes: only the transducer branch was exported to ONNX and its weights were quantized to 8 bits,
following the sherpa-onnx recipe for NeMo FastConformer hybrid models. Nothing was retrained.
"""


def _need(module, install_hint):
    """Import an export-only library, or stop with the fix instead of a traceback."""
    try:
        return __import__(module)
    except ImportError:
        raise SystemExit(f"This step needs {module}, which is not installed here.\n  {install_hint}")


def _prepare_out(out: Path) -> Path:
    """Make a clean output folder, refusing to delete anything that is not
    an earlier export. --out is typed by hand, so a slip must not be able
    to wipe a home folder or a checkout."""
    out = out.resolve()
    if out.parent == out or out == Path.home().resolve() or (out / ".git").exists():
        raise SystemExit(f"Refusing to use {out} as the output folder: it looks like a home or project folder.")
    if out.exists():
        inside = {p.name for p in out.iterdir()}
        if inside and not inside <= EXPORT_FILES | {"full"}:
            raise SystemExit(
                f"{out} already contains other files ({', '.join(sorted(inside - EXPORT_FILES))}).\n"
                "Move them, or pick a different --out folder. Nothing was deleted.")
        shutil.rmtree(out)
    work = out / "full"
    work.mkdir(parents=True)
    return work


def _stamp_metadata(path: Path, meta: dict):
    """Replace a model file's metadata with the notes the speech library
    reads at load time (vocabulary size, normalisation, decoder shape)."""
    onnx = _need("onnx", 'pip install "nemo_toolkit[asr]" onnx onnxruntime')
    model = onnx.load(str(path))
    del model.metadata_props[:]
    for key, value in meta.items():
        prop = model.metadata_props.add()
        prop.key, prop.value = key, str(value)
    onnx.save(model, str(path))


def _write_tokens(out: Path, vocab: list) -> None:
    """tokens.txt: one piece per line with its id, <blk> last. ClipVault
    Studio finds word boundaries from the '▁' piece prefix, so a vocabulary
    without it would produce text with no spaces."""
    with open(out / "tokens.txt", "w", encoding="utf-8") as handle:
        for index, piece in enumerate(vocab):
            handle.write(f"{piece} {index}\n")
        handle.write(f"<blk> {len(vocab)}\n")
    starts = sum(1 for piece in vocab if piece.startswith("▁"))
    print(f"Word list: {len(vocab)} pieces, {starts} of them start a word with '▁'.")
    if not starts:
        print("WARNING: no piece starts with '▁'. ClipVault Studio finds word boundaries "
              "that way, so check before publishing.")


def _verify(out: Path, vocab_size: int, decoder_vocab: int) -> None:
    """Re-open what was written and check the contract sherpa-onnx relies
    on, so a broken export fails here instead of on a user's machine:
    every part present, <blk> the last token, and the encoder metadata
    carrying the vocabulary size the decoder reported (sherpa adds the
    blank itself, so this must not include it)."""
    for part in PARTS:
        if not (out / f"{part}.int8.onnx").is_file():
            raise SystemExit(f"Export is incomplete: {part}.int8.onnx is missing.")
    lines = (out / "tokens.txt").read_text(encoding="utf-8").splitlines()
    if not lines or lines[-1] != f"<blk> {vocab_size}" or len(lines) != vocab_size + 1:
        raise SystemExit("Export is incomplete: tokens.txt does not end with the <blk> line.")
    onnx = _need("onnx", 'pip install "nemo_toolkit[asr]" onnx onnxruntime')
    # The int8 encoder is a quantized copy of the stamped file; metadata
    # survives quantization, and this proves it instead of assuming it.
    meta = {p.key: p.value for p in onnx.load(str(out / "encoder.int8.onnx")).metadata_props}
    if meta.get("vocab_size") != str(decoder_vocab):
        raise SystemExit(f"Encoder metadata says vocab_size={meta.get('vocab_size')!r}, "
                         f"expected {decoder_vocab}. Do not publish this export.")


def export(out: Path):
    nemo_asr = _need("nemo.collections.asr", 'pip install "nemo_toolkit[asr]" onnx onnxruntime')
    torch = _need("torch", 'pip install "nemo_toolkit[asr]" onnx onnxruntime')
    _need("onnxruntime", 'pip install "nemo_toolkit[asr]" onnx onnxruntime')
    from onnxruntime.quantization import QuantType, quantize_dynamic

    work = _prepare_out(out)
    out = out.resolve()
    model = nemo_asr.models.ASRModel.from_pretrained(model_name=SOURCE)

    vocab = list(model.joint.vocabulary)
    _write_tokens(out, vocab)

    model.change_decoding_strategy(decoder_type="rnnt")
    model.eval()
    model.set_export_config({"decoder_type": "rnnt"})
    with torch.no_grad():
        for part in PARTS:
            getattr(model, part).export(str(work / f"{part}.onnx"))

    normalize = model.cfg.preprocessor.normalize
    _stamp_metadata(work / "encoder.onnx", {
        "vocab_size": model.decoder.vocab_size,
        "normalize_type": "" if normalize == "NA" else normalize,
        "pred_rnn_layers": model.decoder.pred_rnn_layers,
        "pred_hidden": model.decoder.pred_hidden,
        "subsampling_factor": 8,
        "model_type": "EncDecHybridRNNTCTCBPEModel",
        "version": "1",
        "model_author": "NeMo",
        "url": f"https://huggingface.co/{SOURCE}",
        "comment": "Only the transducer branch is exported",
    })
    for part in PARTS:
        quantize_dynamic(model_input=str(work / f"{part}.onnx"),
                         model_output=str(out / f"{part}.int8.onnx"),
                         weight_type=QuantType.QUInt8)
    shutil.rmtree(work)
    (out / "README.md").write_text(CREDIT, encoding="utf-8")
    _verify(out, len(vocab), model.decoder.vocab_size)

    archive = out.parent / f"{NAME}.tar.bz2"
    with tarfile.open(archive, "w:bz2") as bundle:
        # One folder named after the model inside the archive: that is the
        # layout ClipVault Studio's downloader expects.
        bundle.add(out, arcname=NAME)
    digest = hashlib.sha256()
    with open(archive, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    size = sum(p.stat().st_size for p in out.iterdir()) / 1e6
    print(f"Done: {out} ({size:.0f} MB), packed as {archive} ({archive.stat().st_size / 1e6:.0f} MB).")
    print(f"Archive SHA-256: {digest.hexdigest()}")


def try_files(folder: Path, files: list):
    """Transcribe each file with the exported model and print the words with their times."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from studio import media, transcribe
    sherpa = transcribe._sherpa()
    recognizer = sherpa.OfflineRecognizer.from_transducer(
        **transcribe._model_files(folder), tokens=str(folder / "tokens.txt"),
        num_threads=transcribe.THREADS, sample_rate=16000, feature_dim=80,
        decoding_method="greedy_search", model_type="nemo_transducer")
    with tempfile.TemporaryDirectory() as tmp:
        for name in files:
            _try_one(recognizer, transcribe, media, Path(name), Path(tmp) / "audio.wav")


def _try_one(recognizer, transcribe, media, source: Path, wav: Path):
    media.extract_audio(source, wav)  # any video or audio -> 16 kHz mono, as the app does
    audio = media.load_audio(wav)
    started = time.time()
    words = []
    for begin, end in transcribe._chunks(audio):
        segment = audio[begin:end].astype("float32") / 32768.0
        if len(segment) < 4800:
            continue
        # Decoded directly here, so the app's own English model is never touched.
        stream = recognizer.create_stream()
        stream.accept_waveform(16000, segment)
        recognizer.decode_stream(stream)
        words += transcribe._words(list(stream.result.tokens),
                                   [float(t) for t in stream.result.timestamps], begin, end)
    took = time.time() - started
    length = len(audio) / 16000
    print(f"\n=== {source}: {length:.0f} s of audio, transcribed in {took:.0f} s "
          f"({length / max(took, 0.1):.0f}x real time)")
    for index in range(0, len(words), 12):
        group = words[index:index + 12]
        print(f"[{group[0]['s']:7.2f}] {' '.join(w['w'] for w in group)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="cmd", required=True)
    make = commands.add_parser("export", help="make the model files and the archive")
    make.add_argument("--out", default=NAME)
    trial = commands.add_parser("try", help="transcribe some files with the exported model")
    trial.add_argument("folder")
    trial.add_argument("files", nargs="+")
    args = parser.parse_args()
    if args.cmd == "export":
        export(Path(args.out))
    else:
        try_files(Path(args.folder).resolve(), args.files)


if __name__ == "__main__":
    main()
