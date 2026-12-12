"""Startup coordinator. Public launcher displays the approved 2 s native splash.
The old rectangular splash is deliberately never displayed. No artificial boot delay.
"""
from PySide6.QtWidgets import QWidget

class SplashScreen(QWidget):
    def __init__(self):
        super().__init__(None)
        self.startup_active=False
    def show(self):
        # The public ORBIT.exe owns the independent, time-bounded animation.
        pass
    def set_step(self, label, index):
        pass
    def fade_out(self, on_finished):
        on_finished()
