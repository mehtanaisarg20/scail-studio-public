import unittest

from pc.server import points_for_trim


class TrimContractTests(unittest.TestCase):
    def test_inclusive_range_keeps_and_rebases_anchors(self):
        points = [
            {"frame": 4, "x": .2, "y": .3, "label": 1},
            {"frame": 10, "x": .5, "y": .6, "label": 0},
            {"frame": 15, "x": .8, "y": .7, "label": 1},
        ]
        self.assertEqual(points_for_trim(points, 10, 15), [
            {"frame": 0, "x": .5, "y": .6, "label": 0,"sourceFrame":10,"trimFrame":0},
            {"frame": 5, "x": .8, "y": .7, "label": 1,"sourceFrame":15,"trimFrame":5},
        ])

    def test_empty_range_has_no_anchors(self):
        self.assertEqual(points_for_trim([{"frame": 2, "label": 1}], 3, 7), [])


if __name__ == "__main__":
    unittest.main()
