"""Offline worker for the optional Faster-Whisper installation."""
import argparse
import json
import os
import re
from pathlib import Path

os.environ['HF_HUB_OFFLINE'] = '1'

import numpy as np
from faster_whisper import WhisperModel
from faster_whisper.vad import VadOptions, get_speech_timestamps
from analysis.japanese_dialogue import JapaneseReader, combine_readings
from analysis.language_id import strong_language


RATE = 16000


def normalized(text):
    return re.sub(r'[\W_]', '', text).lower()


def check_short_phrase(model, samples, a, b, language, words):
    """A clipped onset can change a word. Check the reading again with surrounding sound."""
    left, right = max(0, a - 6 * RATE), min(len(samples), b + 6 * RATE)
    segments, _ = model.transcribe(samples[left:right], language=language, temperature=0,
                                   word_timestamps=True, condition_on_previous_text=False)
    other = [w for segment in segments for w in segment.words or []
             if w.end > w.start and a / RATE - .12 <= left / RATE + (w.start + w.end)/2 <= b / RATE + .12]
    if (other and normalized(''.join(w.word for w in other)) == normalized(''.join(w['text'] for w in words))
            and min(w.probability for w in other) >= .40 and sum(w.probability for w in other)/len(other) >= .72):
        # Keep word boundaries from the voice interval; the context only checks the lexical result.
        return True
    return False


def voice_intervals(samples):
    options = VadOptions(threshold=.4, min_speech_duration_ms=140, min_silence_duration_ms=450,
                         speech_pad_ms=160, max_speech_duration_s=24)
    # Bound VAD memory even for a feature film. Overlap gives each block context at its edges.
    block = RATE * 120
    intervals = []
    for start in range(0, len(samples), block):
        left, right = max(0, start - RATE), min(len(samples), start + block + RATE)
        for span in get_speech_timestamps(samples[left:right], options):
            a = max(start, left + span['start'])
            b = min(start + block, left + span['end'])
            if b <= a:
                continue
            if intervals and a <= intervals[-1][1] + RATE * .22 and b - intervals[-1][0] <= RATE * 28:
                intervals[-1][1] = b
            else:
                intervals.append([a, b])
    return intervals


def recognize(samples, weights, device, compute, japanese=None, mode='auto'):
    spans = voice_intervals(samples)
    if not spans:
        return dict(status='no_speech', language='', languageMode=mode, phrases=[])
    if not (Path(weights) / 'tokenizer.json').is_file():
        raise FileNotFoundError('В каталоге локальной модели речи отсутствует tokenizer.json.')
    model = WhisperModel(weights, device=device, compute_type=compute, cpu_threads=6, local_files_only=True)
    # Detect the original language on actual voices, including material beyond an opening theme.
    chosen = np.linspace(0, len(spans) - 1, min(16, len(spans)), dtype=int)
    sample = np.concatenate([samples[spans[i][0]:min(spans[i][1], spans[i][0] + 3 * RATE)] for i in chosen])
    forced = mode not in ('auto','mixed')
    mixed = mode == 'mixed'
    default, confident = mode, forced
    if not forced:
        vote = model.detect_language(audio=sample, language_detection_segments=2)
        default, confident = vote[0], strong_language(vote,len(sample)/RATE)
        if mode=='auto' and len(spans)>1:
            # A strong but different language in another part of the film switches to per-utterance detection.
            votes = set()
            for indices in np.array_split(chosen, min(3,len(chosen))):
                group = np.concatenate([samples[spans[i][0]:min(spans[i][1],spans[i][0]+4*RATE)] for i in indices])
                if len(group)<1.6*RATE:
                    continue
                local_vote = model.detect_language(audio=group)
                if strong_language(local_vote,len(group)/RATE):
                    votes.add(local_vote[0])
            mixed = len(votes)>1 or bool(votes - {default})
    reader = None
    message = ''
    phrases = []
    for index, (a, b) in enumerate(spans):
        local = []
        offset = a / RATE
        language, reliable = default, confident
        if mixed or not reliable:
            vote = model.detect_language(audio=samples[a:b])
            language, reliable = vote[0], strong_language(vote,(b-a)/RATE)
        if japanese and language=='ja' and reliable and reader is None and not message:
            try:
                reader = JapaneseReader(japanese)
            except (OSError,RuntimeError,ValueError,ImportError):
                message = 'Японская модель проверки недоступна. Распознавание выполнено Whisper.'
        specialist = reader if reliable and language=='ja' else None
        segments, _ = model.transcribe(samples[a:b], language=language, task='transcribe', temperature=0,
                                       word_timestamps=True, condition_on_previous_text=False)
        found = False
        for segment in segments:
            words = [dict(start=round(offset + w.start, 3), end=round(min(b / RATE, offset + w.end), 3),
                          text=w.word, confidence=round(w.probability, 3))
                     for w in segment.words or [] if w.word.strip() and min((b-a)/RATE, w.end) > w.start]
            if not words:
                continue
            letters = normalized(''.join(w['text'] for w in words))
            vocal = bool(re.fullmatch(r'(?:[あぁアァうぅウゥおぉオォえぇエェーっッ]+|(?:は|ハ){3,}|(?:ha){2,}|a+h+|a{3,}|u+g+h+|а{3,})', letters))
            weak = not reliable or segment.avg_logprob < -.85 or segment.no_speech_prob > .55
            kind = 'vocal' if vocal else 'uncertain' if weak else 'speech'
            checked = (not specialist and not vocal and reliable and b-a <= RATE * 5 and
                       (weak or min(w['confidence'] for w in words) < .20) and
                       check_short_phrase(model, samples, a, b, language, words))
            local.append(dict(start=words[0]['start'], end=words[-1]['end'], kind='speech' if checked else kind,
                                checked=bool(checked), words=words))
            found = True
        if not found:
            local.append(dict(start=round(offset, 3), end=round(b / RATE, 3), kind='uncertain', words=[]))
        if specialist:
            # Decode with neighbouring sound, then assign each word to just one voice interval.
            left, right = max(0,a-6*RATE), min(len(samples),b+6*RATE)
            low = max(a/RATE-2.5,(spans[index-1][1]+a)/(2*RATE) if index else 0)
            high = min(b/RATE+1.5,(b+spans[index+1][0])/(2*RATE) if index+1<len(spans) else len(samples)/RATE)
            segments, _ = model.transcribe(samples[left:right], language=language, temperature=0,
                                           word_timestamps=True, condition_on_previous_text=False)
            expanded = [dict(text=w.word,start=round(left/RATE+w.start,3),end=round(left/RATE+w.end,3),
                             confidence=round(w.probability,3)) for segment in segments for w in segment.words or []
                        if w.word.strip() and .001 < w.end-w.start < 2.5 and low <= left/RATE+(w.start+w.end)/2 < high]
            # ReazonSpeech supports ~30 s windows.
            pad = max(0,min(2*RATE,(29*RATE-(b-a))//2))
            left, right = max(0,a-pad), min(len(samples),b+pad)
            reference = specialist.read(samples[left:right],left/RATE,RATE)
            local = combine_readings(local, expanded, reference)
        phrases.extend(dict(v, language=language if reliable else 'und') for v in local)
    languages = {v['language'] for v in phrases}
    return dict(status='ready', language='mul' if len(languages)>1 else next(iter(languages), default), languageMode=mode,
                phrases=phrases, message=message, engine='Whisper + ReazonSpeech' if reader else 'Whisper')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    for arg in ('pcm', 'model', 'output'):
        parser.add_argument('--' + arg, required=True, type=Path)
    parser.add_argument('--device', default='cpu')
    parser.add_argument('--compute', default='int8')
    parser.add_argument('--japanese', type=Path)
    parser.add_argument('--language', default='auto')
    args = parser.parse_args()
    samples = np.memmap(args.pcm, dtype='<f4', mode='r') if args.pcm.stat().st_size else np.empty(0)
    result = recognize(samples, str(args.model), args.device, args.compute, args.japanese, args.language)
    args.output.write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
