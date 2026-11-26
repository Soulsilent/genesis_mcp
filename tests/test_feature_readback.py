import unittest
from feature_readback import compare_single_primitive


class ReadbackTests(unittest.TestCase):
    def test_single_addition_ignores_index_and_counts_duplicates(self):
        before = ['### header\n', '#1 #P 1 1 r300 P 0 0 N\n']
        after = ['#9 #P 1 1 r300 P 0 0 N\n', '#10 #P 1 1 r300 P 0 0 N\n']
        result = compare_single_primitive(before, after, 'mm')
        self.assertEqual(result['status'], 'single_addition_observed')
        self.assertEqual(result['prior_identical_count'], 1)
        self.assertIn('no expected-geometry match', result['warning'])

    def test_unknown_or_multiline_is_indeterminate(self):
        for lines in [['#1 #S P 0', '# #OB 0 0 I'], ['#1 #P 1 1 r3 P 0 0 N ;.foo'], ['#1 #Z abc'], ['#1 #P nan 0 r3 P']]:
            with self.subTest(lines=lines):
                self.assertEqual(compare_single_primitive([], lines, 'mm')['status'], 'indeterminate')

    def test_multiple_additions_and_removal_not_success(self):
        old = ['#1 #L 0 0 1 1 r10 P 0']
        new = ['#1 #L 0 0 2 2 r10 P 0']
        self.assertEqual(compare_single_primitive(old, new, 'mm')['status'], 'indeterminate')
        self.assertEqual(compare_single_primitive([], old + ['#2 #L 0 0 2 2 r10 P 0'], 'mm')['status'], 'indeterminate')

    def test_requires_units_and_unique_index(self):
        with self.assertRaises(ValueError):
            compare_single_primitive([], [], '')
        result = compare_single_primitive([], ['#1 #P 1 1 r3 P 0 0 N', '#1 #P 2 2 r3 P 0 0 N'], 'mm')
        self.assertEqual(result['status'], 'indeterminate')
        result = compare_single_primitive([], ['#01 #P 1 1 r3 P 0 0 N', '#1 #P 2 2 r3 P 0 0 N'], 'mm')
        self.assertEqual(result['status'], 'indeterminate')


if __name__ == '__main__':
    unittest.main()
