"""The section rail down the left of the window, as in Balance Streamer.

One section is open at a time, in the panel beside the readouts and the event log. Clicking the
open section again closes the panel, so the readouts get the whole width. The pump's sections
come first, then the column run's (the Scheduler's pages).
"""

from PyQt6.QtCore import QByteArray, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import QFrame, QLabel, QScrollArea, QToolButton, QVBoxLayout, QWidget

try:
    from PyQt6.QtSvg import QSvgRenderer
except ImportError:  # a Qt without its SVG module: the rail shows words only
    QSvgRenderer = None

# key, rail label, panel title, group, icon: an SVG path in a 24 x 24 box, drawn as a 2 px line.
SECTIONS = (
    ("connect", "Connect", "Connection", "pump", "M9 2v6M15 2v6M6 8h12v4a6 6 0 0 1-12 0zM12 18v4"),
    (
        "controls",
        "Controls",
        "Mode and direction",
        "pump",
        "M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M1 14h6M9 8h6M17 16h6",
    ),
    ("params", "Parameters", "Parameters", "pump", "M12 14l4-4M3.34 19a10 10 0 1 1 17.32 0"),
    (
        "runlog",
        "Run log",
        "Dispense run history",
        "pump",
        "M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01",
    ),
    ("notes", "Notes", "Notes and metadata", "pump", "M12 20h9M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"),
    ("run", "Run", "Column run", "column", "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM10 8l6 4-6 4z"),
    ("setup", "Setup", "Column run set-up", "column", "M3 6h18M3 12h18M3 18h18M7 4v4M15 10v4M11 16v4"),
    ("calendar", "Calendar", "Visits", "column", "M3 5h18v16H3zM16 3v4M8 3v4M3 10h18"),
    ("log", "Column log", "Fraction log", "column", "M3 3h18v18H3zM3 9h18M3 15h18M9 3v18"),
)
SECTION_KEYS = [s[0] for s in SECTIONS]
GROUPS = {"pump": "Pump", "column": "Column run"}
COLUMN_PAGES = {"run": 0, "setup": 1, "calendar": 2, "log": 3}  # the Scheduler's pages
DEFAULT_SECTION = "connect"
_BY_KEY = {s[0]: s for s in SECTIONS}
ICON_COLOR = "#9aa0a6"  # readable on the dark and the light theme
ON_COLOR = "#F04E23"  # Masterflex orange while the section is open
RAIL_STYLE = (
    "#sectionRail QToolButton { border: none; border-radius: 6px; padding: 5px 2px; }"
    "#sectionRail QToolButton:checked { background: rgba(240, 78, 35, 0.18); font-weight: bold; }"
    "#sectionRail QToolButton:hover:!checked { background: palette(alternate-base); }"
    "#sectionRail QLabel { color: grey; font-size: 10px; padding: 6px 0 2px 0; }"
)
BUTTON_WIDTH = 82


def label(key):
    return _BY_KEY[key][1]


def title(key):
    return _BY_KEY[key][2]


def group(key):
    return _BY_KEY[key][3]


def known(key):
    return key in _BY_KEY


def _pixmap(path, color, size):
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" '
        f'stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        f'<path d="{path}"/></svg>'
    )
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(QByteArray(svg.encode())).render(painter)
    painter.end()
    return pixmap


def icon(key, size=40):
    """The section's icon: grey, and orange while its section is open."""
    if QSvgRenderer is None:
        return QIcon()
    path = _BY_KEY[key][4]
    result = QIcon()
    result.addPixmap(_pixmap(path, ICON_COLOR, size), QIcon.Mode.Normal, QIcon.State.Off)
    result.addPixmap(_pixmap(path, ON_COLOR, size), QIcon.Mode.Normal, QIcon.State.On)
    return result


class SectionRail(QScrollArea):
    """A button per section, grouped under Pump and Column run, scrolling when the window is too
    short for them all. ``clicked(key)`` when one is pressed; ``set_open(key)`` shows which one
    is open (None: the panel is closed)."""

    clicked = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        inner.setObjectName("sectionRail")
        inner.setStyleSheet(RAIL_STYLE)
        self.setWidget(inner)
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(0, 0, 6, 0)
        layout.setSpacing(2)
        self.buttons = {}
        last_group = None
        for key, text, panel_title, grp, _path in SECTIONS:
            if grp != last_group:
                if last_group is not None:
                    line = QFrame()
                    line.setFrameShape(QFrame.Shape.HLine)
                    line.setStyleSheet("color: #555;")
                    layout.addWidget(line)
                heading = QLabel(GROUPS[grp].upper())
                heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
                layout.addWidget(heading)
                last_group = grp
            button = QToolButton()
            button.setText(text)
            button.setToolTip(panel_title)
            button.setCheckable(True)
            button.setIcon(icon(key))
            button.setIconSize(QSize(22, 22))
            button.setToolButtonStyle(
                Qt.ToolButtonStyle.ToolButtonTextUnderIcon
                if QSvgRenderer is not None
                else Qt.ToolButtonStyle.ToolButtonTextOnly
            )
            button.setFixedSize(BUTTON_WIDTH, 52 if QSvgRenderer is not None else 32)
            button.clicked.connect(lambda _=False, k=key: self.clicked.emit(k))
            layout.addWidget(button)
            self.buttons[key] = button
        layout.addStretch()
        bar = self.verticalScrollBar().sizeHint().width()
        self.setFixedWidth(BUTTON_WIDTH + 6 + bar)

    def set_open(self, key):
        for k, button in self.buttons.items():
            button.setChecked(k == key)

    def set_attention(self, key, on, tip=""):
        """Mark a section that needs looking at (a swap due, an alarm) with a dot."""
        button = self.buttons[key]
        text = label(key) + (" •" if on else "")
        if button.text() != text:
            button.setText(text)
        button.setToolTip(tip or title(key))
