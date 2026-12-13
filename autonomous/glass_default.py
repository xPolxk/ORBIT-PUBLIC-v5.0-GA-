"""Apply the final workspace-only Glass defaults; preserve native safe-mode contracts."""

EDITS = [
  [
    "orbit/ui/theme.py",
    "    @classmethod\n    def parse(cls, raw):\n        try:\n            parts=raw.split(':')",
    "    @classmethod\n    def for_workspace(cls, raw=''):\n        \"\"\"New installs use native blur; legacy disabled settings become opaque.\"\"\"\n        try:\n            parts=raw.split(':')\n            if len(parts)==3: parts.append('acrylic')\n            active,tint,strength,renderer=parts\n            if active not in ('0','1'): raise ValueError()\n            value=cls(active=='1',tint,int(strength),renderer)\n        except (AttributeError,TypeError,ValueError):\n            return cls(True,renderer='blur')\n        if not value.enabled:\n            return cls(True,value.tint,value.strength,'clear')\n        return value\n\n    @classmethod\n    def parse(cls, raw):\n        try:\n            parts=raw.split(':')"
  ],
  [
    "orbit/ui/main.py",
    "glass=theme.Glass.parse(cfg.value(theme.GLASS_KEY,'')) if cfg.status()==QSettings.Status.NoError else theme.Glass()",
    "glass=theme.Glass.for_workspace(cfg.value(theme.GLASS_KEY,'')) if cfg.status()==QSettings.Status.NoError else theme.Glass.for_workspace()"
  ],
  [
    "orbit/ui/workspace.py",
    "        self._glass=theme.Glass()\n        self._glass_button=switch('Liquid Glass (expérimental)','Activer puis relancer ORBIT si nécessaire. Les trois modes de verre conservent le cadre arrondi. Désactivation visuelle immédiate ; cadre standard au prochain lancement.', self.toggle_glass)\n        self._glass_status=QLabel(''); self._glass_status.setObjectName('Subtle'); self._glass_status.setWordWrap(True); self._glass_status.setIndent(14); layout.addWidget(self._glass_status)",
    "        self._glass=theme.Glass.for_workspace()"
  ],
  [
    "orbit/ui/workspace.py",
    "        self._glass_renderer=QPushButton('Transparent lissé'); self._glass_renderer.clicked.connect(self.toggle_glass_renderer)\n        action('Mode du verre','Transparent : coins lissés ; Verre flouté : flou Windows expérimental, contour natif ; Opaque : sans transparence, coins lissés.',self._glass_renderer)",
    "        self._glass_renderer=QPushButton('Verre flouté'); self._glass_renderer.clicked.connect(self.toggle_glass_renderer)\n        action('Mode du verre','Transparent : coins lissés ; Verre flouté : flou Windows si disponible ; Opaque : sans transparence, coins lissés.',self._glass_renderer)\n        self._glass_status=QLabel(''); self._glass_status.setObjectName('Subtle'); self._glass_status.setWordWrap(True); self._glass_status.setIndent(14); layout.addWidget(self._glass_status)"
  ],
  [
    "orbit/ui/workspace.py",
    "lambda *_: self.change_glass(theme.Glass()))",
    "lambda *_: self.change_glass(theme.Glass.for_workspace()))"
  ],
  [
    "orbit/ui/workspace.py",
    "if getattr(self,'_glass_button',None) is not None: self.sync_glass_controls()",
    "if getattr(self,'_glass_status',None) is not None: self.sync_glass_controls()"
  ],
  [
    "orbit/ui/workspace.py",
    "try: self._glass=theme.Glass.parse(config.value(theme.GLASS_KEY,'')) if config.status()==QSettings.Status.NoError else theme.Glass()\n        except Exception: self._glass=theme.Glass()",
    "try: self._glass=theme.Glass.for_workspace(config.value(theme.GLASS_KEY,'')) if config.status()==QSettings.Status.NoError else theme.Glass.for_workspace()\n        except Exception: self._glass=theme.Glass.for_workspace()"
  ],
  [
    "orbit/ui/workspace.py",
    "        self._glass_button.setChecked(self._glass.enabled)\n        self._glass_button.setText('Activé' if self._glass.enabled else 'Désactivé')\n",
    ""
  ],
  [
    "orbit/ui/workspace.py",
    "    def toggle_glass(self):\n        self.change_glass(replace(self._glass,enabled=not self._glass.enabled))\n\n",
    ""
  ],
  [
    "tests/test_liquid_glass.py",
    "    def test_new_preferences_and_renderer_roundtrip(self):",
    "    def test_workspace_glass_defaults_and_legacy_migration(self):\n        for raw in ('',None,'invalid','1:#bad:0:blur'):\n            value=theme.Glass.for_workspace(raw)\n            self.assertTrue(value.enabled)\n            self.assertEqual(value.renderer,'blur')\n        for mode in ('acrylic','blur','clear'):\n            saved=theme.Glass(True,'#360832',10,mode)\n            self.assertEqual(theme.Glass.for_workspace(saved.serialize()),saved)\n        legacy=theme.Glass(False,'#360832',10,'acrylic')\n        self.assertEqual(theme.Glass.for_workspace(legacy.serialize()),\n                         theme.Glass(True,'#360832',10,'clear'))\n\n    def test_new_preferences_and_renderer_roundtrip(self):"
  ]
]

def patch_workspace_glass(comp, patch):
    paths=[]
    for name, old, new in EDITS:
        path=comp/name
        patch(path,old,new)
        if path not in paths: paths.append(path)
    for path in paths:
        compile(path.read_text(encoding='utf-8'),str(path),'exec')
    return paths
