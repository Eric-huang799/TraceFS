"""Adaptive visual-encoder profiles are pure selection logic and need no GPU."""
import unittest

from tracefs.visual_profile import batch_for_vram, choose_profile

GIB = 1024 ** 3


class VisualProfileTests(unittest.TestCase):
    def test_batch_uses_device_capacity_and_free_memory_headroom(self):
        self.assertEqual(batch_for_vram(16 * GIB, 11 * GIB), 24)
        self.assertEqual(batch_for_vram(24 * GIB, 20 * GIB), 32)
        self.assertEqual(batch_for_vram(16 * GIB, 5 * GIB), 8)
        self.assertEqual(batch_for_vram(8 * GIB, 7 * GIB), 12)

    def test_cpu_profile_keeps_one_image_batch_and_fp32(self):
        profile = choose_profile(device="cpu", name="CPU", total_bytes=0,
                                 free_bytes=0, bf16=False, cpu_count=16)
        self.assertEqual(profile["precision"], "fp32")
        self.assertEqual(profile["batch"], 1)
        self.assertEqual(profile["mode"], "auto")
        self.assertEqual(profile["budget"], 256)
        self.assertEqual(profile["threads"], 6)


if __name__ == "__main__":
    unittest.main()
