"""BIS.5 density curve and rendered stylesheet contracts (not Windows visual proof)."""
import unittest
from orbit.ui import theme, liquid_glass


class BIS5DensityTests(unittest.TestCase):
    def test_density_lift_at_eighty(self):
        g=theme.Glass(True,'#307d71',80)
        c=theme.native_palette(theme.colors_for(theme.Appearance('dark','#5084cf'),glass=g))
        previous=max(theme.input_safe_opacity(80),theme.native_opacity(c))
        self.assertEqual(previous,209)
        self.assertEqual(theme.root_opacity(c,g),224)
        self.assertIn('QWidget#OrbitRoot { background: '+theme.rgba_color(c['sidebar'],224),theme.palette_style(c,g,True))

    def test_curve_preserves_endpoints_and_is_monotonic(self):
        for mode in ('dark','light'):
            g=theme.Glass(True)
            c=theme.native_palette(theme.colors_for(theme.Appearance(mode),glass=g))
            values=[theme.root_opacity(c,theme.Glass(True,strength=d)) for d in range(101)]
            self.assertEqual(values[0],max(24,theme.native_opacity(c)))
            self.assertEqual(values[-1],255)
            self.assertEqual(values,sorted(values))
            for d,alpha in enumerate(values):
                self.assertGreaterEqual(alpha,theme.input_safe_opacity(d))

    def test_rounded_radius_unchanged(self):
        self.assertEqual(liquid_glass.ROUND_RADIUS,28)
