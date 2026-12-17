import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

from server.frame_depth import FrameDepth


class SmallObjectDepthTest(unittest.TestCase):
    def test_geometry_frame_registers_visible_scene_and_retains_subjects_at_opposite_edges(self):
        from server.frame_composition import Composition, canvas_size, placement, scene_window

        subjects = [dict(kind='person', name='Фигура', pose='Стоит спиной', box=[370, 715, 410, 840])]
        source = dict(viewport=[0, 0, 1000, 840], scene='Коридор', subjects=subjects)
        left, top, right, bottom = scene_window(source, (1920, 1080), '16:9')
        self.assertEqual((top, bottom), (0, 908))
        self.assertAlmostEqual((right-left)/(bottom-top), 16/9, places=2)
        self.assertEqual(placement((right-left, bottom-top), '16:9', True), (0, 80, 1536, 864))
        self.assertEqual(canvas_size('9:16', True), (1024, 1536))
        for x in (10, 947):
            subjects.append(dict(name='Предмет', kind='prop', pose='Лежит', box=[x, 420, x+40, 460]))
        self.assertEqual(scene_window(source, (1920, 1080), '16:9'), (0, 0, 1920, 908))
        self.assertEqual(scene_window(source, (1920, 1080), '9:16'), (0, 0, 1920, 908))
        with self.assertRaises(ValueError):
            Composition.model_validate(dict(source, viewport=[1000, 0, 999, 1000]))

    def test_geometry_frame_restores_local_silhouettes_without_surface_texture_or_overlay(self):
        width, height = 480, 270
        y, x = np.indices((height, width))
        texture = np.uint8(74 + ((x // 5 + y // 4) % 3))
        frame = Image.fromarray(np.stack((texture, texture, texture + 15), axis=2))
        art = ImageDraw.Draw(frame)
        art.polygon([(69, 88), (74, 78), (77, 86), (86, 86), (89, 80), (94, 90), (87, 95), (71, 94)],
                    fill=(190, 42, 28))
        art.ellipse((300, 145, 317, 158), fill=(210, 210, 210))
        art.rectangle((0, 230, width, height), fill=(11, 21, 19))
        art.rectangle((35, 240, 52, 255), fill=(235, 30, 40))

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'frame.png'
            frame.save(path)
            builder = FrameDepth(Path(directory))
            builder.session = object()
            plane = Image.new('L', frame.size, 72)
            with patch.object(builder, 'render', return_value=plane) as inference:
                detailed = builder.picture(path, details=True)
                plain = builder.picture(path)
                self.assertEqual(builder.picture(path, details=True), detailed)
                sheet, boxes = builder.objects(path)
                self.assertTrue(any(abs(x - .165) < .02 and abs(y - .32) < .03 for x, y, _, _ in boxes))
                with Image.open(BytesIO(sheet)) as reference:
                    self.assertEqual(reference.mode, 'RGB')
                    # The lower interface strip is hidden without displacing the scene.
                    self.assertEqual(reference.getpixel((42, 249)), (126, 126, 126))
                inference.assert_called_once()
            with Image.open(BytesIO(detailed)) as enhanced, Image.open(BytesIO(plain)) as base:
                self.assertEqual(enhanced.mode, 'L')
                delta = np.abs(np.asarray(enhanced).astype(int) - np.asarray(base))
                self.assertGreater(delta[90, 78], 30)
                self.assertGreater(delta[152, 308], 30)
                self.assertLess(delta[79, 81], 8)  # Concave gap between the tips.
                self.assertLessEqual(delta[:65].max(), 3)
                self.assertLessEqual(delta[235:].max(), 3)

    def test_geometry_frame_without_small_objects_keeps_the_same_jpeg(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'blank.png'
            frame = Image.new('RGB', (80, 120), 'gray')
            frame.save(path)
            builder = FrameDepth(Path(directory))
            builder.session = object()
            with patch.object(builder, 'render', return_value=Image.new('L', frame.size, 200)) as inference:
                self.assertEqual(builder.picture(path), builder.picture(path, details=True))
                self.assertIsNone(builder.objects(path))
                self.assertIsNone(builder.objects(path, overview=False))
                inference.assert_called_once()

    def test_overview_keeps_two_occluded_figures_even_without_local_proposals(self):
        from server.frame_details import small_object_guides

        frame = Image.new('RGB', (400, 240), (68, 87, 76))
        art = ImageDraw.Draw(frame)
        for x in (120, 230):
            art.ellipse((x-10, 59, x+10, 82), fill=(215, 152, 100))
            art.rectangle((x-17, 85, x+17, 169), fill=(120, 32, 34))
        art.rectangle((151, 105, 222, 240), fill=(72, 70, 76))
        depth = Image.new('L', frame.size, 86)
        with (patch('server.frame_details.object_regions', return_value=[]),
              patch('server.frame_details.colour_regions', return_value=[])):
            _, overview, locations = small_object_guides(frame, depth)
            self.assertEqual(locations, ())
            self.assertEqual(overview.size, frame.size)
            for x in (120, 230):
                red, green, blue = overview.getpixel((x, 70))
                self.assertGreater(red, green + 35)
                self.assertGreater(green, blue + 25)
            self.assertLess(max(overview.getpixel((180, 135))), 95)
            _, old_sheet, _ = small_object_guides(frame, depth, overview=False)
            self.assertIsNone(old_sheet)
