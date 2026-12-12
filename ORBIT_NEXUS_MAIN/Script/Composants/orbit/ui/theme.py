"""Local appearance. No Windows settings are modified; safe palette fallbacks."""
from dataclasses import dataclass
from functools import lru_cache
import re
from string import Template

DEFAULT_ACCENT = '#6658d3'
MODES = {'Sombre': 'dark', 'Clair': 'light', 'Système': 'system'}
KEY = 'workspace/appearance_v1'


def valid_color(value):
    return isinstance(value, str) and re.fullmatch(r'#[0-9a-fA-F]{6}', value) is not None


@dataclass(frozen=True)
class Appearance:
    mode: str = 'dark'
    accent: str = DEFAULT_ACCENT
    follow_windows_accent: bool = False

    def __post_init__(self):
        if self.mode not in MODES.values() or not valid_color(self.accent) or not isinstance(self.follow_windows_accent,bool):
            raise ValueError('Apparence invalide.')
        object.__setattr__(self, 'accent', self.accent.lower())

    def serialize(self):
        return self.mode + ':' + self.accent + (':windows' if self.follow_windows_accent else '')

    @classmethod
    def parse(cls, raw):
        if isinstance(raw, str):
            try:
                parts=raw.split(':')
                if len(parts)==2: return cls(*parts)
                if len(parts)==3 and parts[2]=='windows': return cls(parts[0],parts[1],True)
            except (TypeError, ValueError):
                pass
        return cls()


# Separate preference so the experimental annex does not change the main branch.
GLASS_KEY = 'workspace/liquid_glass_bis_v1'

@dataclass(frozen=True)
class Glass:
    enabled: bool = False
    tint: str = '#8660b5'
    strength: int = 45
    renderer: str = 'acrylic'

    def __post_init__(self):
        if type(self.enabled) is not bool or not valid_color(self.tint) or type(self.strength) is not int or not 0 <= self.strength <= 100 or self.renderer not in ('acrylic','blur','clear'):
            raise ValueError('Verre invalide.')
        object.__setattr__(self,'tint',self.tint.lower())

    def serialize(self):
        return f'{int(self.enabled)}:{self.tint}:{self.strength}:{self.renderer}'

    @classmethod
    def parse(cls, raw):
        try:
            parts=raw.split(':')
            if len(parts)==3: parts.append('acrylic')
            active,tint,strength,renderer=parts
            if active not in ('0','1'): raise ValueError()
            return cls(active=='1',tint,int(strength),renderer)
        except (AttributeError,TypeError,ValueError):
            return cls()


@lru_cache(maxsize=2048)
def luminance(color):
    rgb = [int(color[i:i+2], 16)/255 for i in (1, 3, 5)]
    return sum(weight*(v/12.92 if v <= .04045 else ((v+.055)/1.055)**2.4)
               for weight, v in zip((.2126,.7152,.0722),rgb))


def contrast(a,b):
    lo,hi = sorted((luminance(a),luminance(b)))
    return (hi+.05)/(lo+.05)


@lru_cache(maxsize=4096)
def mix(a,b,weight):
    return '#' + ''.join(f'{round(int(a[i:i+2],16)*(1-weight)+int(b[i:i+2],16)*weight):02x}' for i in (1,3,5))


def foreground(background):
    return max(('#ffffff','#101114','#000000'), key=lambda c:contrast(c,background))


def legible(color, background, minimum=4.5):
    if contrast(color,background) >= minimum:
        return color
    target = foreground(background)
    for i in range(1,21):
        result=mix(color,target,i/20)
        if contrast(result,background) >= minimum:
            return result
    return target


def resolved_mode(appearance, system_mode=None):
    if appearance.mode != 'system':
        return appearance.mode
    return system_mode if system_mode in ('light','dark') else 'dark'


def colors_for(appearance=Appearance(), system_mode=None, system_accent=None, glass=Glass()):
    light=resolved_mode(appearance,system_mode)=='light'
    if light:
        colors=dict(bg='#f7f8fa',sidebar='#f7f8fa',nav_card='#e9ecf1',panel='#ffffff',base='#ffffff',alt='#f0f2f7',
                    text='#20242e',subtle='#515a6c',section='#454f61',border='#9ba4b5',
                    button='#e8ebf2',hover='#dce1ec',disabled='#c7cdd7',disabled_text='#515a6c',
                    menu='#ffffff',graph='#f0f2f7',grid='#b7bfcc',high='#13663e',medium='#815000',low='#a52834')
    else:
        colors=dict(bg='#17181b',sidebar='#17181b',nav_card='#2c2e34',panel='#20242b',base='#1c1f25',alt='#20242b',
                    text='#e8eaf0',subtle='#a1a8b5',section='#aeb5c2',border='#626979',
                    button='#292e38',hover='#343b48',disabled='#22252b',disabled_text='#9197a3',
                    menu='#252a33',graph='#1d2027',grid='#626979',high='#58d68d',medium='#f5b041',low='#ec7063')
    # Flat, tinted surfaces emulate frosted glass without touching native composition.
    # Dense surfaces use their original palette in opaque/fallback mode.
    if glass.enabled:
        weight=glass.strength/100*.24
        for key in ('sidebar','nav_card','button','hover','menu'):
            colors[key]=mix(colors[key],glass.tint,weight)
        for key in ('sidebar','nav_card','button','hover','menu'):
            while contrast(colors['text'],colors[key]) < 4.5:
                colors[key]=mix(colors[key],colors['bg'],.25)
        colors['subtle']=legible(colors['subtle'],colors['sidebar'])
        colors['section']=legible(colors['section'],colors['sidebar'])
    colors['setting_panel']=mix(colors['panel'],glass.tint,glass.strength/100*.18) if glass.enabled else colors['panel']
    colors['setting_panel']=colors['setting_panel'] if contrast(colors['text'],colors['setting_panel'])>=4.5 else colors['panel']
    accent=system_accent.lower() if appearance.follow_windows_accent and valid_color(system_accent) else appearance.accent
    colors['accent']=accent
    colors['on_accent']=foreground(accent)
    colors['accent_hover']=mix(accent,colors['on_accent'],.10)
    colors['on_hover']=foreground(colors['accent_hover'])
    colors['selection']=mix(colors['base'],accent,.15)
    colors['nav_hover']=mix(colors['nav_card'],colors['text'],.07)
    colors['nav_selection']=mix(colors['nav_card'],accent,.20)
    colors['nav_selection_text']=legible(colors['text'],colors['nav_selection'])
    colors['nav_focus']=legible(accent,colors['nav_selection'],3)
    colors['selection_text']=legible(colors['text'],colors['selection'])
    colors['focus']=legible(accent,colors['hover'],3)
    colors['accent_text']=legible(accent,colors['bg'] if light else colors['panel'])
    for key in ('high','medium','low'):
        colors[key]=legible(colors[key],colors['selection'])
    colors['bar']=legible(accent,colors['graph'],3)
    return colors


_TEMPLATE=Template('''
QMainWindow, QWidget { background: $bg; color: $text; font-family: 'Segoe UI'; font-size: 10pt; }
QFrame#Sidebar, QScrollArea#SidebarScroll, QWidget#SidebarSecondary { background: $sidebar; }
QStackedWidget#MainPages { background: $bg; }
QLabel { background: transparent; }
QLabel#Brand { font-size: 18pt; font-weight: 700; color: $text; }
QLabel#Subtle { color: $subtle; }
QLabel#BrandSubtitle { color: $subtle; font-size: 7pt; font-weight: 400; }
QPushButton#GroupHeader { text-align: left; background: $panel; border: 0; border-radius: 6px; padding: 9px 10px; font-weight: 600; }
QPushButton#GroupHeader:hover { background: $hover; }
QScrollArea { border: none; background: transparent; }
QScrollBar:vertical { background: transparent; width: 9px; margin: 3px 1px; border: none; }
QScrollBar:horizontal { background: transparent; height: 9px; margin: 1px 3px; border: none; }
QScrollBar::handle:vertical { background: $subtle; min-height: 28px; border-radius: 2px; margin: 0 2px; }
QScrollBar::handle:horizontal { background: $subtle; min-width: 28px; border-radius: 2px; margin: 2px 0; }
QScrollBar::handle:hover { background: $text; margin: 0; border-radius: 3px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; border: none; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }

QLabel#Section { color: $section; font-size: 9pt; font-weight: 600; }
QLabel#StatValue { font-size: 12pt; font-weight: 700; color: $accent_text; }
QLabel#AnalyticsMetric { font-size: 13pt; font-weight: 600; color: $accent_text; }
QFrame#StatCard { background: $panel; border: 1px solid $border; border-radius: 7px; }
QWidget#SettingRow { background: $panel; border: 0; border-radius: 7px; }
QWidget#SettingRow QLabel { background: transparent; }
QLabel#SettingTitle { font-weight: 600; }
QPushButton#SettingAction { background: $button; border: 1px solid $border; border-radius: 6px; padding: 6px 12px; text-align: center; }
QPushButton#SettingAction:hover { background: $hover; }
QPushButton#SettingAction:focus { border: 2px solid $focus; }
QPushButton#SettingAction:disabled { background: $disabled; color: $disabled_text; }
QPushButton#Switch { background: transparent; border: none; }
QLineEdit, QComboBox, QDateEdit { background: $base; border: 1px solid $border; border-radius: 8px; padding: 6px 9px; color: $text; selection-background-color: $accent; selection-color: $on_accent; }
QLineEdit:focus, QComboBox:focus, QDateEdit:focus, QPushButton:focus, QTreeWidget:focus { border: 2px solid $focus; }
QPushButton { background: $button; color: $text; border: 1px solid $border; border-radius: 8px; padding: 6px 10px; }
QPushButton:disabled { background: $disabled; color: $disabled_text; border-color: $border; }
QPushButton:hover { background: $hover; }
QPushButton#Primary { background: $accent; color: $on_accent; font-weight: 600; }
QPushButton#Primary:hover { background: $accent_hover; color: $on_hover; }
QPushButton#Switch, QPushButton#Switch:hover, QPushButton#Switch:checked, QPushButton#Switch:disabled { background: transparent; border: none; }
QPushButton#Nav { text-align: left; padding: 7px 10px; background: transparent; border: 1px solid transparent; color: $subtle; }
QPushButton#Nav:checked { background: $selection; color: $selection_text; border-left: 3px solid $focus; }
QPushButton#Nav:focus { border: 2px solid $focus; }
QPushButton#SidebarNav { text-align: left; padding: 8px 10px; background: $nav_card; border: 1px solid transparent; border-radius: 7px; color: $text; }
QPushButton#SidebarNav:hover { background: $nav_hover; }
QPushButton#SidebarNav:checked { background: $nav_selection; color: $nav_selection_text; border-left: 3px solid $nav_focus; }
QPushButton#SidebarNav:focus { border: 2px solid $nav_focus; }
QPushButton#SidebarNav:checked:focus { border-left: 3px solid $nav_focus; }
QPushButton#SidebarIcon { background: $nav_card; border: 1px solid transparent; border-radius: 7px; padding: 8px 0px; }
QPushButton#SidebarIcon:hover { background: $nav_hover; }
QPushButton#SidebarIcon:checked { background: $nav_selection; border-left: 3px solid $nav_focus; }
QPushButton#SidebarIcon:focus { border: 2px solid $nav_focus; }
QPushButton#SidebarGroup { text-align: left; background: $nav_card; border: 1px solid transparent; border-radius: 7px; padding: 8px 10px; font-weight: 600; }
QPushButton#SidebarGroup:hover { background: $nav_hover; }
QPushButton#SidebarGroup:focus { border: 2px solid $nav_focus; }
QPushButton#Primary:focus { border: 2px solid $on_accent; }
QPushButton#Primary:disabled { background: $disabled; color: $disabled_text; border-color: $border; }
QTreeWidget { background: $base; alternate-background-color: $alt; border: 1px solid $border; border-radius: 10px; }
QHeaderView::section { background: $panel; color: $section; border: none; border-right: 1px solid $border; border-bottom: 1px solid $border; padding: 7px 8px; font-weight: 600; }
QTreeWidget::item { padding: 4px; border-bottom: 1px solid $border; }
QTreeWidget::item:selected { background: $selection; color: $selection_text; }
QComboBox QAbstractItemView, QCalendarWidget QAbstractItemView { background: $base; color: $text; selection-background-color: $accent; selection-color: $on_accent; }
QMenu { background: $menu; color: $text; border: 1px solid $border; }
QMenu::item:selected { background: $selection; color: $selection_text; }
QToolTip { background: $panel; color: $text; border: 1px solid $border; padding: 4px; }
''')


def palette_style(palette, glass, native=False):
    # The palette is mutable at the call site; cache an immutable snapshot only.
    return _palette_style(tuple(sorted(palette.items())),glass,bool(native))


@lru_cache(maxsize=16)
def _palette_style(items,glass,native):
    palette=dict(items)
    style=_TEMPLATE.substitute(palette)
    if glass.enabled and not native:
        # A restrained simulated sheen only on the navigation and settings.
        # Never apply it to the three history counters or the data grid.
        def sheen(color):
            end=mix(color,palette['text'],.045)
            if contrast(palette['text'],end)<4.5: end=color
            return 'qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 '+end+',stop:1 '+color+')'
        style+='\nQFrame#Sidebar, QScrollArea#SidebarScroll { background: '+sheen(palette['sidebar'])+'; }'
        style+='\nQWidget#SettingRow { background: '+sheen(palette['setting_panel'])+'; }'
    if glass.enabled and native:
        # One native backdrop, continuous contrast veil and lighter local layers.
        # The material differs by opacity/tint, not by an independent blur radius.
        rgba=rgba_color(palette['sidebar'],root_opacity(palette,glass))
        def material(key,foregrounds=('text','subtle','section'),minimum=32):
            color,alpha=layer_material(palette,glass,key,foregrounds,minimum)
            return rgba_color(color,alpha)
        rim='border-top: 1px solid rgba(255,255,255,95); border-left: 1px solid rgba(255,255,255,40); border-right: 1px solid rgba(0,0,0,45); border-bottom: 1px solid rgba(0,0,0,90);'
        guard=material('sidebar')
        style+='\nQMainWindow#OrbitWindow, QScrollArea#SidebarScroll, QWidget#SidebarViewport, QStackedWidget#MainPages { background: transparent; } QWidget#OrbitRoot { background: '+rgba+'; }'
        style+='\nQFrame#Sidebar, QWidget#HistoryPage { background: transparent; } QWidget#SidebarSecondary { background: transparent; }'
        style+='\nQWidget#LiquidWorkspace, QWidget#LiquidBody, QWidget#LiquidSettingsViewport, QWidget#LiquidSettingsSection, QWidget#LiquidGlassContainer { background: transparent; }'
        style+='\nQWidget#LiquidSettingsContent, QWidget#LiquidAuxPage { background: transparent; }'
        # Nonzero title-bar alpha keeps the entire drag region hittable.
        style+='\nQWidget#LiquidTitleBar { background: '+guard+'; '+rim+' } QWidget#LiquidResizeStrip { background: '+guard+'; }'
        # Text and transparent PNG wordmark sit directly on the continuous veil.
        style+='\nQFrame#Sidebar > QLabel, QWidget#HistoryPage > QLabel, QWidget#LiquidSettingsContent > QLabel, QWidget#LiquidSettingsSection > QLabel, QWidget#LiquidAuxPage > QLabel, QWidget#LiquidGlassContainer > QLabel, QWidget#HistoryStatusSurface QLabel { background: transparent; border: none; }'
        style+='\nQSplitter#HistorySplitter, QScrollArea#LiquidInspectorScroll, QWidget#LiquidInspectorViewport, QWidget#LiquidInspectorBody { background: transparent; }'
        style+='\nQPushButton#SidebarNav, QPushButton#SidebarIcon, QPushButton#SidebarGroup { background: '+material('nav_card',('text',))+'; '+rim+' }'
        style+='\nQPushButton#SidebarNav:hover, QPushButton#SidebarIcon:hover, QPushButton#SidebarGroup:hover { background: '+material('nav_hover',('text',))+'; }'
        style+='\nQPushButton#SidebarNav:checked, QPushButton#SidebarIcon:checked { background: '+palette['nav_selection']+'; border-left: 3px solid '+palette['nav_focus']+'; }'
        style+='\nQWidget#SettingRow { background: '+material('setting_panel')+'; '+rim+' }'
        style+='\nQWidget#SettingRow QLabel { background: transparent; }'
        style+='\nQPushButton#GroupHeader { background: '+material('panel',('text',))+'; '+rim+' }'
        style+='\nQPushButton#SettingAction, QWidget#HistoryPage QPushButton, QWidget#LiquidAuxPage QPushButton { background: '+material('button',('text',))+'; '+rim+' }'
        style+='\nQPushButton#SettingAction:hover, QWidget#HistoryPage QPushButton:hover, QWidget#LiquidAuxPage QPushButton:hover, QPushButton#GroupHeader:hover { background: '+material('hover',('text',))+'; }'
        style+='\nQWidget#HistoryPage QPushButton#Primary { background: '+palette['accent']+'; color: '+palette['on_accent']+'; }'
        style+='\nQWidget#HistoryPage QPushButton#Primary:hover { background: '+palette['accent_hover']+'; color: '+palette['on_hover']+'; }'
        style+='\nQPushButton#SettingAction:disabled, QWidget#HistoryPage QPushButton:disabled, QWidget#LiquidAuxPage QPushButton:disabled { background: '+palette['disabled']+'; color: '+palette['disabled_text']+'; }'
        style+='\nQPushButton#SettingAction:focus, QWidget#HistoryPage QPushButton:focus, QWidget#LiquidAuxPage QPushButton:focus, QPushButton#SidebarNav:focus, QPushButton#SidebarIcon:focus, QPushButton#SidebarGroup:focus, QPushButton#GroupHeader:focus { border: 2px solid '+palette['focus']+'; }'
        style+='\nQFrame#StatCard { background: '+material('panel',('text','subtle','section','accent_text'))+'; '+rim+' }'
        style+='\nQFrame#StatCard QLabel { background: transparent; }'
        style+='\nQWidget#LiquidAuxPage QLabel#AnalyticsMetric { background: transparent; }'
        # Only the main history grid changes; dialogs and other data tables stay opaque.
        grid_roles=('text','subtle','section','high','medium','low')
        grid=material('base',grid_roles,72)
        alternate=material('alt',grid_roles,85)
        style+='\nQTreeWidget#HistoryTree { background: '+grid+'; alternate-background-color: '+alternate+'; }'
        style+='\nQWidget#HistoryViewport, QWidget#HistoryHeaderViewport, QTreeWidget#HistoryTree QHeaderView { background: transparent; }'
        style+='\nQTreeWidget#HistoryTree QHeaderView::section { background: '+material('panel',('section',),88)+'; }'
        style+='\nQTreeWidget#HistoryTree::item:selected { background: '+palette['selection']+'; color: '+palette['selection_text']+'; }'
        style+='\nQWidget#HistoryPage QLineEdit#HistorySearch { background: '+material('base',('text','subtle'),54)+'; }'
        style+='\nQWidget#HistoryStatusSurface { background: '+material('panel')+'; border-radius: 6px; '+rim+' }'
        # Keep the Settings inputs and structure on the same material; popups remain opaque.
        style+='\nQWidget#LiquidSettingsContent QComboBox, QWidget#LiquidSettingsContent QLineEdit, QWidget#LiquidSettingsContent QDateEdit { background: '+material('base',('text','subtle'),54)+'; }'
    # Opaque client material remains solid, but the outer layered surface must
    # stay transparent behind the antialiased central-widget mask.
    style+='\nQMainWindow#OrbitWindow[orbitRounded="true"] { background: transparent; }'
    # Caption controls intentionally do not inherit card/button chrome.
    style+='\nQWidget#LiquidTitleBar QPushButton { background: transparent; color: '+palette['text']+'; border: 0; border-radius: 0; padding: 0; }'
    style+='\nQWidget#LiquidTitleBar QPushButton:hover { background: '+palette['hover']+'; }'
    style+='\nQWidget#LiquidTitleBar QPushButton:pressed { background: '+palette['selection']+'; color: '+palette['selection_text']+'; }'
    style+='\nQWidget#LiquidTitleBar QPushButton:focus { border: 1px solid '+palette['focus']+'; }'
    style+='\nQWidget#LiquidTitleBar QPushButton#LiquidClose:hover { background: #c42b1c; color: #ffffff; }'
    style+='\nQWidget#LiquidTitleBar QPushButton#LiquidClose:pressed { background: #a4261a; color: #ffffff; }'
    return style


def input_safe_opacity(density):
    """Never paint zero-alpha pixels on the full client input surface."""
    return round(24+(255-24)*max(0,min(100,density))/100)


def rgba_color(color,alpha):
    rgb=[int(color[i:i+2],16) for i in (1,3,5)]
    return f'rgba({rgb[0]}, {rgb[1]}, {rgb[2]}, {alpha})'


def surface_opacity(palette,color,foregrounds,density):
    """Conservative minimum alpha, with opaque fallback if no alpha qualifies."""
    alpha=_minimum_surface_alpha(color,tuple(palette[fg] for fg in foregrounds))
    return round(alpha+(255-alpha)*density/100)


@lru_cache(maxsize=256)
def _minimum_surface_alpha(color,inks):
    for alpha in range(120,256):
        if all(contrast(ink,mix(bg,color,alpha/255))>=4.5
               for bg in ('#000000','#ffffff') for ink in inks):
            return alpha
    return 255


def root_opacity(palette,glass):
    """A shared contrast veil with a nonzero hit-test surface at every density."""
    # BIS.5: modest density lift, preserving both endpoints and the contrast floor.
    # At 80%, the root alpha increases from 209 to 224 before the safety floor.
    density=glass.strength/100
    lifted=density + 0.4*density*(1-density)
    return max(round(24+231*lifted),native_opacity(palette))


def layer_material(palette,glass,key,foregrounds,minimum=32):
    """Compute alpha relative to the already-painted root, not raw wallpaper."""
    backdrops=tuple(mix(bg,palette['sidebar'],root_opacity(palette,glass)/255)
                    for bg in ('#000000','#ffffff'))
    inks=tuple(palette[f] for f in foregrounds)
    tinted=mix(palette[key],glass.tint,.12*glass.strength/100)
    start=round(minimum+(255-minimum)*(glass.strength/100)**2)
    for color in (tinted,palette[key]):
        for alpha in range(start,256):
            if all(contrast(ink,mix(bg,color,alpha/255))>=4.5
                   for ink in inks for bg in backdrops):
                return color,alpha
    # The original opaque palette is the conservative fallback for unusual accents.
    return palette[key],255


def native_palette(palette):
    """Keep muted labels legible without forcing an almost opaque scrim.
    Only used after an accepted native request; other modes are unchanged.
    """
    result=palette.copy()
    light_ink=luminance(result['text'])>.5
    backdrop=mix('#ffffff' if light_ink else '#000000',result['sidebar'],175/255)
    target='#ffffff' if light_ink else '#000000'
    for key in ('subtle','section'):
        for step in range(21):
            candidate=mix(result[key],target,step/20)
            if contrast(candidate,backdrop)>=4.5:
                result[key]=candidate
                break
        else:
            result[key]=target
    # Keep semantic table ink and accent counters readable across both row colors.
    # The root and table materials are convex blends of these endpoints.
    safe_alpha=native_opacity(result)
    backgrounds=[mix(bg,result['sidebar'],safe_alpha/255) for bg in ('#000000','#ffffff')]
    backgrounds += [result[key] for key in ('base','alt','panel','selection','setting_panel')]
    for key in ('accent_text','high','medium','low'):
        for step in range(21):
            candidate=mix(result[key],target,step/20)
            if all(contrast(candidate,bg)>=4.5 for bg in backgrounds):
                result[key]=candidate
                break
        else:
            result[key]=target
    return result


def native_opacity(palette):
    """Minimum scrim opacity for legibility over arbitrary light/dark backdrops."""
    for alpha in range(160,256):
        if all(contrast(palette[fg],mix(bg,palette['sidebar'],alpha/255))>=4.5
               for bg in ('#000000','#ffffff') for fg in ('text','subtle','section')):
            return alpha
    return 255



def style_for(appearance=Appearance(), system_mode=None, glass=Glass()):
    return palette_style(colors_for(appearance,system_mode,glass=glass),glass)


STYLE=style_for()
_current=colors_for()


def current():
    return _current


def system_mode(app):
    try:
        from PySide6.QtCore import Qt
        scheme=app.styleHints().colorScheme()
        if scheme==Qt.ColorScheme.Light: return 'light'
        if scheme==Qt.ColorScheme.Dark: return 'dark'
    except (AttributeError,RuntimeError,ImportError):
        pass
    return None


def windows_accent():
    """Read Windows' DWM accent (ABGR), never write the registry."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\DWM',0,winreg.KEY_READ) as key:
            value,kind=winreg.QueryValueEx(key,'AccentColor')
        if kind==winreg.REG_DWORD and isinstance(value,int) and 0<=value<=0xffffffff:
            return f'#{value & 255:02x}{(value >> 8) & 255:02x}{(value >> 16) & 255:02x}'
    except (ImportError,OSError,AttributeError,TypeError):
        pass
    return None


def apply(app, appearance, glass=Glass(), native=False):
    global _current
    mode=system_mode(app) if appearance.mode=='system' else None
    palette=colors_for(appearance,mode,windows_accent() if appearance.follow_windows_accent else None,glass)
    if native and glass.enabled: palette=native_palette(palette)
    # A global setStyleSheet repolishes the entire widget hierarchy. Do not
    # repeat it when the effective appearance has not changed (e.g. re-show).
    style=palette_style(palette,glass,native=native)
    palette_key=tuple(sorted(palette.items()))
    previous=getattr(app,'_orbit_theme_palette_key',None)
    if previous==palette_key and app.styleSheet()==style:
        _current=palette
        return
    # Native calendar/menu/dialog controls also use the application palette.
    try:
        from PySide6.QtGui import QPalette, QColor
    except ImportError:  # simulated Qt tests only
        pass
    else:
        p=QPalette()
        for role, key in {'Window':'bg','WindowText':'text','Base':'base','AlternateBase':'alt',
                          'Text':'text','Button':'button','ButtonText':'text','Highlight':'accent',
                          'HighlightedText':'on_accent','ToolTipBase':'panel','ToolTipText':'text',
                          'PlaceholderText':'subtle','Link':'accent_text'}.items():
            p.setColor(getattr(QPalette.ColorRole,role),QColor(palette[key]))
        for role in ('WindowText','Text','ButtonText'):
            p.setColor(QPalette.ColorGroup.Disabled,getattr(QPalette.ColorRole,role),QColor(palette['disabled_text']))
        if previous!=palette_key:
            app.setPalette(p)
    if app.styleSheet()!=style:
        app.setStyleSheet(style)
    app._orbit_theme_palette_key=palette_key
    _current=palette
