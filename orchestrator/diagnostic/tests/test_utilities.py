import unittest
from bounds import clamp
from text import slugify


class UtilityTests(unittest.TestCase):
    def test_clamp(self):
        for value, low, high, expected in [(-2, 0, 5, 0), (9, 0, 5, 5),
                (3, 0, 5, 3), (1.5, 1, 2, 1.5), (4, 3, 3, 3)]:
            with self.subTest(value=value):
                self.assertEqual(clamp(value, low, high), expected)

    def test_invalid_bounds(self):
        with self.assertRaises(ValueError):
            clamp(1, 4, 2)

    def test_slugify(self):
        for value, expected in [('Hello, World!', 'hello-world'),
                ('  A---B__C  ', 'a-b-c'), ('', ''), ('...!!!', ''),
                ('Room 5090', 'room-5090')]:
            with self.subTest(value=value):
                self.assertEqual(slugify(value), expected)


if __name__ == '__main__':
    unittest.main()
