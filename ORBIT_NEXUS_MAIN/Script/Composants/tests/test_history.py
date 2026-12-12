"""Tests du moteur de recherche, indépendant de Qt et de Windows."""
import csv
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from orbit.core import history, storage
from orbit.core.db import connection
from orbit.collectors import sources


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = self.root / 'activity.db'
        self.today = date(2026, 12, 6)
        for name, value in {'DATA_DIR': self.root, 'DB_PATH': self.db, 'CONFIG_PATH': self.root / 'settings.json'}.items():
            patcher = patch.object(storage, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        storage.ensure_db()
        self.add('rapport', self.stamp(0, 0), 'ÉTÉ_100%.docx', note='À vérifier')
        self.add('today', self.stamp(0, 23), 'photo.jpg')
        self.add('yesterday', self.stamp(-1, 23), 'rapport.txt')
        self.add('week', self.stamp(-6, 0), 'archive.zip')
        self.add('old', self.stamp(-7, 23), 'ancien.txt')
        self.add('unknown', 0, 'référence.docx', source=sources.SRC_RECENTDOCS, reliability=sources.REL_LOW, category=sources.CAT_REFERENCE)

    def stamp(self, offset, hour):
        day = self.today + timedelta(days=offset)
        return datetime(day.year, day.month, day.day, hour).timestamp()

    def add(self, key, stamp, name, source=sources.SRC_RECENT_LNK, reliability=sources.REL_MEDIUM, category=sources.CAT_FILE_OPENED, note=''):
        with connection(self.db) as con:
            con.execute('INSERT INTO events(shortcut_path,target_path,event_time,source,display_name,category,reliability,note) VALUES(?,?,?,?,?,?,?,?)',
                        (key, f'C:\\Documents\\{name}' if source == sources.SRC_RECENT_LNK else None, stamp, source, name, category, reliability, note))

    def query(self, filters=history.Filters(), page=0, size=200):
        return history.query_page(self.db, filters, page, size, self.today)

    def names(self, filters):
        return [r[3] for r in self.query(filters)[0]]

    def test_calendar_boundaries_today_yesterday_week(self):
        self.assertEqual(self.names(history.Filters(period="Aujourd'hui")), ['photo.jpg', 'ÉTÉ_100%.docx'])
        self.assertEqual(self.names(history.Filters(period='Hier')), ['rapport.txt'])
        self.assertEqual(len(self.names(history.Filters(period='7 derniers jours'))), 4)
        self.assertEqual(len(self.names(history.Filters(period='30 derniers jours'))), 5)

    def test_custom_range_inclusive(self):
        self.assertEqual(self.names(history.Filters(period='Personnalisée', start=self.today-timedelta(days=1), end=self.today)), ['photo.jpg','ÉTÉ_100%.docx','rapport.txt'])

    def test_invalid_date_range(self):
        with self.assertRaises(ValueError):
            self.query(history.Filters(period='Personnalisée', start=self.today, end=self.today-timedelta(days=1)))

    def test_search_unicode_and_literals(self):
        self.assertEqual(self.names(history.Filters(term='été_100%')), ['ÉTÉ_100%.docx'])
        self.assertEqual(self.names(history.Filters(term='À VÉRIFIER')), ['ÉTÉ_100%.docx'])
        self.assertEqual(self.names(history.Filters(term="%' OR 1=1 --")), [])

    def test_combined_filters(self):
        self.assertEqual(self.names(history.Filters(term='docx', source=sources.SRC_RECENTDOCS, reliability=sources.REL_LOW, category=sources.CAT_REFERENCE)), ['référence.docx'])
        self.assertEqual(self.names(history.Filters(term='docx', source=sources.SRC_RECENTDOCS, reliability=sources.REL_HIGH)), [])

    def test_unknown_dates(self):
        self.assertEqual(self.names(history.Filters(period=history.UNKNOWN_DATE)), ['référence.docx'])
        self.assertIsNone(history.event_datetime(0))

    def test_legacy_jumplist_suffix_filter(self):
        self.add('legacy', 0, 'legacy.txt', source='Jump List (historique)')
        self.assertEqual(self.names(history.Filters(source=sources.SRC_JUMPLIST)), ['legacy.txt'])

    def test_pagination_clamping_and_counts(self):
        first,count,page,total,today_count = self.query(size=2)
        second = self.query(page=1,size=2)[0]
        last,_,page2,_,_ = self.query(page=99,size=2)
        self.assertEqual((count,page,total,today_count,page2),(6,0,6,2,2))
        self.assertEqual(len({r[3] for r in first+second+last}),6)
        self.assertEqual(self.query(history.Filters(term='absent'),page=99)[1:3],(0,0))

    def test_stable_tie_break(self):
        self.add('tie', self.stamp(0,23), 'newer-id.txt')
        self.assertEqual(self.query(size=1)[0][0][3],'newer-id.txt')
        self.assertEqual(self.query(page=1,size=1)[0][0][3],'photo.jpg')

    def test_export_all_filtered_not_only_current_page(self):
        for i in range(205):
            self.add(f'bulk{i}', self.stamp(0,12), f'bulk{i}.txt')
        f=history.Filters(term='bulk')
        self.assertEqual(len(self.query(f)[0]),200)
        dest=self.root/'historique.csv'
        self.assertEqual(history.export_filtered(self.db,dest,f,self.today),205)
        with dest.open(encoding='utf-8-sig',newline='') as stream:
            self.assertEqual(len(list(csv.reader(stream,delimiter=';'))),206)

    def test_export_unknown_date_and_formula_safety(self):
        self.add('formula',0,'=1+1',source=sources.SRC_RECENTDOCS,note='\t=evil')
        dest=self.root/'export.csv'
        self.assertEqual(history.export_filtered(self.db,dest,history.Filters(period=history.UNKNOWN_DATE),self.today),2)
        with dest.open(encoding='utf-8-sig',newline='') as stream:
            rows=list(csv.reader(stream,delimiter=';'))
        self.assertEqual(rows[1][0],history.UNKNOWN_DATE)
        self.assertEqual(rows[1][1],"'=1+1")
        self.assertEqual(rows[1][-1],"'\t=evil")

    def test_export_failure_preserves_existing_file(self):
        dest=self.root/'existing.csv'
        dest.write_text('original')
        with patch.object(history.os,'replace',side_effect=OSError('locked')):
            with self.assertRaises(OSError):
                history.export_filtered(self.db,dest,history.Filters(),self.today)
        self.assertEqual(dest.read_text(),'original')
        self.assertFalse(list(self.root.glob('.orbit-export-*')))

    def test_export_refuses_database_alias(self):
        dest=self.root/'alias.csv'
        try:
            os.link(self.db,dest)
        except OSError:
            self.skipTest('Liens physiques non disponibles sur ce système')
        with self.assertRaises(ValueError):
            history.export_filtered(self.db,dest,history.Filters(),self.today)
        self.assertEqual(self.query()[1],6)

    def test_storage_guard_covers_project_root_after_reorganization(self):
        project=Path(storage.__file__).resolve().parents[2]
        with self.assertRaises(ValueError):
            storage.save_storage_path(project)


if __name__ == '__main__':
    unittest.main()
