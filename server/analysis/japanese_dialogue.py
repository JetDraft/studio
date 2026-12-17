"""Cross-check Japanese dialogue against an independent, broadcast-trained RNN-T."""
import re
import unicodedata


def spelling(text):
    # Whisper may write the same spoken reading in hiragana or katakana.
    chars = unicodedata.normalize('NFKC', text)
    return ''.join(chr(ord(c) + 96) if 'ぁ' <= c <= 'ゖ' else c for c in chars if c.isalnum())


class JapaneseReader:
    def __init__(self, folder):
        import sherpa_onnx
        def weight(role):
            path = folder / (role + '-epoch-99-avg-1.int8.onnx')
            if not path.is_file():
                raise FileNotFoundError(path.name)
            return str(path)
        self.model = sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=weight('encoder'), decoder=weight('decoder'), joiner=weight('joiner'),
            tokens=str(folder / 'tokens.txt'), num_threads=4, decoding_method='modified_beam_search')

    def read(self, audio, offset, rate):
        stream = self.model.create_stream()
        stream.accept_waveform(rate, audio)
        self.model.decode_stream(stream)
        result = stream.result
        return [(token, offset + at) for token, at in zip(result.tokens, result.timestamps)]


def combine_readings(original, expanded, reference):
    """Only add words outside a VAD boundary when both recognizers hear them nearby."""
    result = list(original)
    text = ''.join(spelling(t) for t,_ in reference)
    times = [at for token,at in reference for _ in spelling(token)]
    def supported(key, start, end):
        if len(set(key)) < 2:
            return False
        for match in re.finditer(re.escape(key),text):
            points = times[match.start():match.end()]
            # RNN-T sometimes emits the last character in the trailing silence.
            # Two distinct aligned emissions also localize the matched phrase.
            anchors = {t for t in points if start-.25 <= t <= end+.45}
            if start-.55 <= points[-1] <= end+.8 or len(anchors)>=2:
                return True
        return False
    groups = []
    for word in expanded:
        if (not groups or word['start'] - groups[-1][-1]['end'] > .21 or
                re.search(r'[、。,.!?！？]$', groups[-1][-1]['text'].strip())):
            groups.append([])
        groups[-1].append(word)
    for words in groups:
        start, end = words[0]['start'], words[-1]['end']
        reading = ''.join(w['text'] for w in words)
        key = spelling(reading)
        if len(set(key)) < 2 or end-start > 20:
            continue
        # RNN-T's first token can be emitted at the window boundary. Require a later,
        # locally aligned token as well as agreement on the complete lexical sequence.
        if not supported(key,start,end):
            continue
        hits = [old for old in result if min(end,old['end']) > max(start,old['start'])]
        for old in hits:
            if old['kind']=='speech' and spelling(''.join(w['text'] for w in old['words'])) == key:
                old['checked'] = True
                break
        else:
            if any(old['kind']=='speech' and spelling(''.join(w['text'] for w in old['words'])) not in key for old in hits):
                continue
            result = [old for old in result if old not in hits]
            if not hits and len(key) <= 4 and end-start <= 1.3:
                # Keep a short utterance intact across a picture cut (Japanese tokens can be single kana).
                words = [dict(start=start,end=end,text=reading,confidence=min(w['confidence'] for w in words))]
            result.append(dict(start=start,end=end,kind='speech',checked=True,words=words))
    for old in result:
        if old.get('checked') or old['kind']=='vocal':
            continue
        nearby = ''.join(token for token,at in reference if old['start']-.26 <= at <= old['end']+.33)
        first = spelling(''.join(w['text'] for w in old['words']))
        alt = spelling(nearby)
        if supported(first,old['start'],old['end']):
            old.update(kind='speech',checked=True)
        elif len(alt)>1 and first != alt and not (first and (first in alt or alt in first)):
            old.update(kind='uncertain', alternative=nearby)
    return sorted(result,key=lambda v:v['start'])
