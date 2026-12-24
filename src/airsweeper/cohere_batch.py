# /// script
# requires-python = "==3.12.*"
# dependencies = ["torch==2.16.0", "transformers==5.27.1", "accelerate==1.16.0", "numpy==2.5.5"]
# ///
"""One local GPU batch. Keep Torch in its own interpreter and release CUDA on exit."""

import importlib
import json
import math
import os
import sys

import numpy as np


def budget(seconds):
    """Allow subword pieces and punctuation at fast radio speech rates."""
    return 8 + math.ceil(12 * seconds)


def decode(model, processor, samples, torch):
    batch = processor.apply_transcription_request(
        samples, language="en", transcript_mode="verbatim"
    ).to("cuda", dtype=model.dtype)
    limits = [budget(len(x) / 16000) for x in samples]
    output = model.generate(
        **batch, max_new_tokens=max(limits), output_scores=True, return_word_timestamp_logits=True
    )
    texts = processor.decode(
        output.sequences, skip_special_tokens=True, audio_chunk_index=batch["audio_chunk_index"]
    )
    ids = output.sequences[:, -len(output.scores) :]
    scores = torch.stack(
        [
            logits.float().softmax(-1).gather(1, token[:, None]).squeeze(1)
            for logits, token in zip(output.scores, ids.T, strict=True)
        ],
        dim=1,
    ).tolist()
    # This is a speech span, not forced alignment. Keep one segment per short transmission.
    blank = processor.alignment_tokenizer.convert_tokens_to_ids(processor.word_start_token)
    frames = output.alignment_logits.word_timestamp_logits.argmax(-1).tolist()
    lengths = batch["attention_mask"].sum(-1).tolist()
    results = []
    for i, tokens in enumerate(ids.tolist()):
        eos = model.generation_config.eos_token_id
        count = tokens.index(eos) if eos in tokens else 0
        active = [
            j for j, label in enumerate(frames[i][: math.ceil(lengths[i] / 8)]) if label != blank
        ]
        complete = 0 < count < limits[i] and bool(active)
        results.append(
            {
                "text": texts[i].strip(),
                "start": max(0, (active[0] - 2) * 0.08) if active else 0,
                "end": min(len(samples[i]) / 16000, (active[-1] + 3) * 0.08) if active else 0,
                "confidence": min(scores[i][:count]) if complete else 0.0,
            }
        )
    return results


def main(torch):
    os.environ.update(HF_HUB_OFFLINE="1", TOKENIZERS_PARALLELISM="false")
    transformers = importlib.import_module("transformers")
    torch.set_num_threads(1)
    torch.cuda.set_per_process_memory_fraction(0.48)
    directory = sys.argv[1]
    processor = transformers.AutoProcessor.from_pretrained(directory, local_files_only=True)
    model = transformers.AutoModelForSpeechSeq2Seq.from_pretrained(
        directory, device_map="cuda", dtype=torch.bfloat16, use_kernels=False, local_files_only=True
    ).eval()
    lengths = json.loads(sys.stdin.buffer.readline())
    audio = np.frombuffer(sys.stdin.buffer.read(), dtype="<f4")
    samples = np.split(audio, np.cumsum(lengths)[:-1])
    with torch.inference_mode():
        try:
            size = int(sys.argv[2]) if len(sys.argv) > 2 else len(samples)
            results = []
            for first in range(0, len(samples), size):
                results.extend(decode(model, processor, samples[first : first + size], torch))
            print(json.dumps(results, allow_nan=False))
        except (ValueError, IndexError, OverflowError) as error:
            # The parent can split bad inputs. Loading failures still stop the job.
            raise SystemExit(65) from error


if __name__ == "__main__":
    torch = importlib.import_module("torch")
    try:
        main(torch)
    except torch.cuda.OutOfMemoryError:
        sys.exit(75)
