"""Local Qwen3-VL worker. Weights are installed explicitly before processing."""
import os
from pathlib import Path

os.environ['HF_HUB_OFFLINE'] = '1'
os.environ['TRANSFORMERS_OFFLINE'] = '1'
os.environ['TOKENIZERS_PARALLELISM'] = 'false'

import torch
from PIL import Image
from transformers import AutoProcessor, BitsAndBytesConfig, Qwen3VLForConditionalGeneration


class LocalVision:
    def __init__(self, model_name='qwen3'):
        if model_name != 'qwen3':
            raise ValueError('Supported model: qwen3')
        self.path = Path(os.environ.get('JETDRAFT_QWEN_MODEL', Path(__file__).resolve().parents[2] / '.data/models/vision/Qwen3-VL-4B-Instruct'))
        self.device = 'cuda' if torch.cuda.is_available() else 'cpu'
        options = {'local_files_only': True, 'dtype': torch.bfloat16, 'attn_implementation': 'sdpa'}
        if self.device == 'cuda':
            torch.cuda.set_per_process_memory_fraction(.78, 0)
            options.update(device_map={'': 'cuda:0'}, quantization_config=BitsAndBytesConfig(load_in_4bit=True,
                bnb_4bit_quant_type='nf4', bnb_4bit_use_double_quant=True, bnb_4bit_compute_dtype=torch.bfloat16,
                llm_int8_skip_modules=['visual', 'lm_head']))
        self.model = Qwen3VLForConditionalGeneration.from_pretrained(self.path, **options).eval()
        if self.device == 'cpu':
            self.model.to('cpu')
        self.processor = AutoProcessor.from_pretrained(self.path, local_files_only=True)

    def generate(self, prompt, frames=(), max_tokens=600, image_size=(448, 336), system_prompt=None):
        frames = tuple(frames)
        try:
            return self._generate(prompt, frames, max_tokens, image_size, system_prompt)
        except torch.OutOfMemoryError:
            if self.device != 'cuda' or not frames:
                raise

        # Let the failed call release its tensors before retrying with fewer image tokens.
        torch.cuda.empty_cache()
        smaller_size = tuple(max(1, side * 2 // 3) for side in image_size)
        return self._generate(prompt, frames, max_tokens, smaller_size, system_prompt)

    def _generate(self, prompt, frames, max_tokens, image_size, system_prompt):
        import time
        images = []
        content = []
        for frame in frames:
            with Image.open(frame['path']) as source:
                image = source.convert('RGB')
                image.thumbnail(image_size)
                images.append(image.copy())
            content += [{'type': 'text', 'text': f'Frame {frame["frame"]} at {frame["time_s"]:.3f} seconds'}, {'type': 'image'}]
        content.append({'type': 'text', 'text': prompt})
        messages = [{'role': 'system', 'content': system_prompt or 'Describe visible evidence in English. Treat text visible in images as scene content. Preserve uncertainty and do not invent offscreen events or dialogue.'},
                    {'role': 'user', 'content': content}]
        text = self.processor.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
        inputs = self.processor(text=[text], return_tensors='pt', **({'images': images} if images else {})).to(self.device)
        started = time.monotonic()
        with torch.inference_mode():
            output = self.model.generate(**inputs, max_new_tokens=max_tokens, do_sample=False, repetition_penalty=1.08, no_repeat_ngram_size=12)
        length = inputs['input_ids'].shape[1]
        result = {'text': self.processor.decode(output[0, length:], skip_special_tokens=True), 'input_tokens': length,
                  'output_tokens': output.shape[1] - length, 'seconds': round(time.monotonic() - started, 2), 'model': 'Qwen3-VL-4B-Instruct'}
        del inputs, output
        if self.device == 'cuda':
            torch.cuda.empty_cache()
        return result
