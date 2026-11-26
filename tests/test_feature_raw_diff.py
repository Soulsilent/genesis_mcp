import unittest
from feature_raw_diff import compare_raw_snapshots


class RawSnapshotTests(unittest.TestCase):
    def test_mixed_surface_and_text_renumbered(self):
        before = ['### title\n', '#1 #S P 0\n', '#    #OB 1 2 I\n', '#    #OC 3 4 5 6 N\n', '#    #OE\n', "#2 #T 1 3 standard P 0 N 1 1 1 'TEST' 1;.x\n", '\n']
        after = ['### title\n', '#90 #S P 0\n', '#    #OB 1 2 I\n', '#    #OC 3 4 5 6 N\n', '#    #OE\n', '\n', "#8 #T 1 3 standard P 0 N 1 1 1 'TEST' 1;.x\n"]
        result = compare_raw_snapshots(before, after)
        self.assertEqual(result['status'], 'normalized_records_equal')
        self.assertFalse(result['indexed_order_equal'])
        self.assertFalse(result['exact_lines_equal'])
        self.assertTrue(compare_raw_snapshots(before, before)['exact_lines_equal'])
        self.assertTrue(compare_raw_snapshots(before, before)['indexed_order_equal'])

    def test_contour_change_reports_both_versions(self):
        before = ['#1 #S P 0', '#    #OB 0 0 I', '#    #OS 1 2', '#    #OE']
        after = ['#2 #S P 0', '#    #OB 0 0 I', '#    #OS 2 2', '#    #OE']
        result = compare_raw_snapshots(before, after)
        self.assertEqual(result['status'], 'differences_observed')
        self.assertEqual(result['removed'][0]['raw_lines'][2], '#    #OS 1 2')
        self.assertEqual(result['added'][0]['raw_lines'][2], '#    #OS 2 2')

    def test_duplicate_and_prefix_fail_closed(self):
        self.assertEqual(compare_raw_snapshots([], ['#01 #P a', '#1 #P b'])['status'], 'indeterminate')
        self.assertEqual(compare_raw_snapshots(['unknown'], [])['status'], 'indeterminate')
        self.assertEqual(compare_raw_snapshots([], ['### fatal error'])['status'], 'indeterminate')
        self.assertEqual(compare_raw_snapshots(['### units mm', '#1 #P a'], ['### units inch', '#1 #P a'])['status'], 'differences_observed')
        self.assertEqual(compare_raw_snapshots([], [])['status'], 'indeterminate')

    def test_surface_alternate_prefix_and_whitespace(self):
        valid = ['#1 #S\tP 0', '#OB 1 2 I', '#OS 2 2', '#OE']
        self.assertEqual(compare_raw_snapshots(valid, valid)['status'], 'normalized_records_equal')
        truncated = ['#1 #S\tP 0', '#OB 1 2 I']
        self.assertEqual(compare_raw_snapshots(truncated, truncated)['status'], 'indeterminate')

    def test_truncated_surface_is_indeterminate(self):
        for records in [
            ['#1 #S P 0', '#    #OB 1 2 I'],
            ['#1 #S P 0', '#    #OE', '#    #OB 1 2 I'],
            ['#1 #S P 0', '#    #OB 1 2 I', '#    #OB 3 4 I', '#    #OE', '#    #OE'],
            ['#1 #S P 0', '#OB 0 0 I', '#OE', '#OS 999 999'],
            ['#1 #S P 0', '#OS 1 1', '#OB 0 0 I', '#OE'],
            ['#1 #S P 0', '#OB 0 0 I', '#OE', '#SE', '#OB 1 1 I', '#OE'],
        ]:
            with self.subTest(records=records):
                self.assertEqual(compare_raw_snapshots(records, records)['status'], 'indeterminate')

    def test_multiplicity(self):
        result = compare_raw_snapshots(['#1 #P a'], ['#2 #P a', '#3 #P a'])
        self.assertEqual(result['added'], [{'raw_lines': ['#P a'], 'count': 1}])


if __name__ == '__main__':
    unittest.main()
