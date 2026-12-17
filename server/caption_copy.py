"""Add subtitles to an already exported local MP4 using the studio's timeline."""
import argparse
import json
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from .caption_overlay import burn_script, caption_filter
from .media import audio_cuts, ffmpeg, process


def caption_copy(project, source, *, output=None):
    source = Path(source).resolve(strict=True)
    output = Path(output) if output else source.with_name(source.stem + ' — с субтитрами.mp4')
    if output.exists():
        raise FileExistsError(f'Файл уже существует. Сохраните его под другим именем. {output}')
    durations = [frames / 24 for _, _, frames in audio_cuts(project, preview=False)]
    def tracks(f):
        data = process(['ffprobe','-v','error','-show_entries','stream=codec_type,width,height,duration','-of','json',str(f)])
        return json.loads(data)['streams']
    streams = tracks(source)
    video = next(s for s in streams if s['codec_type'] == 'video')
    if not math.isclose(float(video['duration']), sum(durations), abs_tol=1/24):
        raise ValueError('Длительность видео не совпадает с монтажом. Откройте соответствующую версию проекта.')
    text = burn_script(project, durations, video['width'], video['height'])
    if not text:
        raise ValueError('Нет размеченных реплик для вывода в кадр.')
    with TemporaryDirectory(dir=output.parent) as folder:
        script = Path(folder) / 'captions.ass'
        script.write_text(text, encoding='utf-8')
        result = Path(folder) / 'result.mp4'
        ffmpeg(['-i', source, '-map','0:v:0','-map','0:a?', '-vf',caption_filter(script),
                '-c:v','libx264','-crf','15','-preset','medium','-pix_fmt','yuv420p',
                '-c:a','copy','-movflags','+faststart',result])
        rendered = tracks(result)
        if (not math.isclose(float(rendered[0]['duration']), float(video['duration']), abs_tol=.042)
                or sum(s['codec_type']=='audio' for s in streams) != sum(s['codec_type']=='audio' for s in rendered)):
            raise ValueError('Не удалось сохранить длительность или звуковые дорожки.')
        # Create the new name atomically, preserving an existing delivery even on a race.
        if os.name == 'nt':
            result.rename(output)
        else:
            os.link(result, output)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('timeline', type=Path)
    parser.add_argument('video', type=Path)
    args = parser.parse_args()
    data = json.loads(args.timeline.read_text(encoding='utf-8-sig'))
    project = data.get('project', data)
    print(caption_copy(project, args.video))


if __name__ == '__main__':
    main()
