"""Measure audio/visual lag using the original SyncNet embeddings on a tracked face."""
import argparse
import json
import sys
from pathlib import Path

import numpy as np
import torch
from python_speech_features import mfcc
from scipy.io import wavfile


def measure(folder, crops, wave):
    sys.path.insert(0, str(folder))
    from SyncNetModel import S
    torch.set_num_threads(min(4, torch.get_num_threads()))
    model = S()
    model.load_state_dict(torch.load(folder / 'syncnet_v2.model', weights_only=True, map_location='cpu', encoding='latin1'))
    model.eval()
    rate, audio = wavfile.read(wave)
    if rate != 16000 or audio.ndim != 1:
        raise ValueError('SyncNet requires 16 kHz mono audio.')
    features = torch.from_numpy(mfcc(audio, rate).T.copy()).float()[None, None, :, :]
    video = np.load(crops, mmap_mode='r')
    count = min(len(video), len(audio) // 640) - 5
    shift = min(10, (count - 8) // 3)
    if shift < 3:
        return None
    visual, speech = [], []
    with torch.inference_mode():
        for start in range(0, count, 8):
            stop = min(count, start + 8)
            window = torch.from_numpy(np.array(video[start:stop + 4])).permute(3, 0, 1, 2).float()
            visual.append(model.forward_lip(torch.stack([window[:, i:i+5] for i in range(stop-start)])))
            speech.append(model.forward_aud(torch.cat([features[:, :, :, 4*i:4*i+20] for i in range(start, stop)])))
        visual, speech = torch.cat(visual), torch.cat(speech)
        # Compare the same inner frames at every lag; edge padding biases short lines toward zero.
        distances = torch.stack([(visual[shift:count-shift] - speech[shift+d:count-shift+d]).norm(dim=1).mean()
                                 for d in range(-shift, shift + 1)])
    index = int(distances.argmin())
    return dict(lag=index - shift, confidence=round(float(distances.median() - distances[index]), 3),
                distance=round(float(distances[index]), 3), window=shift)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    for argument in ('models', 'crops', 'wave'):
        parser.add_argument(argument, type=Path)
    args = parser.parse_args()
    print(json.dumps(measure(args.models, args.crops, args.wave)))
