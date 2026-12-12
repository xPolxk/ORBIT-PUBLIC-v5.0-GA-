"""RC2 material contracts; synthetic composition, not rendered Windows pixels."""
import unittest
from itertools import product
from orbit.ui import theme


class RC2GlassTests(unittest.TestCase):
    def test_text_backgrounds_removed_and_wrappers_transparent(self):
        g=theme.Glass(True)
        c=theme.native_palette(theme.colors_for(glass=g))
        s=theme.palette_style(c,g,True)
        self.assertIn('QFrame#Sidebar > QLabel, QWidget#HistoryPage > QLabel',s)
        self.assertIn('QWidget#HistoryStatusSurface QLabel { background: transparent; border: none; }',s)
        self.assertIn('QWidget#LiquidAuxPage QLabel#AnalyticsMetric { background: transparent; }',s)
        self.assertIn('QWidget#LiquidInspectorViewport, QWidget#LiquidInspectorBody { background: transparent; }',s)

    def test_scoped_glass_and_opaque_fallback(self):
        g=theme.Glass(True)
        c=theme.colors_for(glass=g)
        native=theme.palette_style(c,g,True)
        opaque=theme.palette_style(c,g,False)
        for selector in ('QTreeWidget#HistoryTree','QWidget#HistoryPage QLineEdit#HistorySearch','QWidget#HistoryStatusSurface','QWidget#LiquidSettingsContent QDateEdit'):
            self.assertIn(selector+' { background: rgba(',native)
            self.assertNotIn(selector+' { background: rgba(',opaque)
        self.assertIn('QTreeWidget { background: '+c['base'],native)
        self.assertIn('QMenu { background: '+c['menu'],native)
        self.assertIn('QTreeWidget#HistoryTree::item:selected { background: '+c['selection'],native)

    def test_shared_veil_and_material_contrast(self):
        cases=(('base',('text','subtle','section','high','medium','low'),72),
               ('alt',('text','subtle','section','high','medium','low'),85),
               ('panel',('text','subtle','section','accent_text'),32),
               ('setting_panel',('text','subtle','section'),32),
               ('base',('text','subtle'),54))
        for mode,tint,density,accent in product(('dark','light'),('#360832','#ffffff','#000000','#ff0000','#00ff00','#8660b5'),(0,25,45,75,100),('#6658d3','#ffffff','#000000','#ff0000')):
            g=theme.Glass(True,tint,density)
            c=theme.native_palette(theme.colors_for(theme.Appearance(mode,accent),glass=g))
            root_alpha=theme.root_opacity(c,g)
            self.assertGreaterEqual(root_alpha,160)
            roots=[theme.mix(bg,c['sidebar'],root_alpha/255) for bg in ('#000000','#ffffff')]
            for fg,root in product(('text','subtle','section','accent_text'),roots):
                self.assertGreaterEqual(theme.contrast(c[fg],root),4.5)
            for key,roles,minimum in cases:
                color,alpha=theme.layer_material(c,g,key,roles,minimum)
                self.assertGreaterEqual(alpha,minimum)
                for fg,root in product(roles,roots):
                    self.assertGreaterEqual(theme.contrast(c[fg],theme.mix(root,color,alpha/255)),4.5,(mode,tint,density,accent,key,fg))

    def test_default_layers_more_dense_for_grid_and_full_density_opaque(self):
        for mode in ('dark','light'):
            for density in (0,25,45,75,100):
                g=theme.Glass(True,strength=density)
                c=theme.native_palette(theme.colors_for(theme.Appearance(mode),glass=g))
                a=theme.layer_material(c,g,'panel',('text','subtle','section','accent_text'),32)[1]
                b=theme.layer_material(c,g,'base',('text','subtle','section','high','medium','low'),72)[1]
                self.assertGreaterEqual(b,a)
                if density==100:
                    self.assertEqual((a,b,theme.root_opacity(c,g)),(255,255,255))
                else:
                    self.assertLess(a,b)
                    self.assertLess(b,255)
