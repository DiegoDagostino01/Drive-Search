"""Lightweight, centralised stylesheet for the Drive Search GUI."""
from __future__ import annotations

EATON_BLUE = "#0073B7"
EATON_BLUE_DARK = "#005B91"

STYLESHEET = f"""
QWidget {{ font-size: 10pt; }}
QLabel {{ color: #333333; }}
QLineEdit {{
    padding: 5px;
    border: 1px solid #c4c4c4;
    border-radius: 4px;
    background: #ffffff;
}}
QLineEdit:focus {{ border: 1px solid {EATON_BLUE}; }}
QPushButton {{
    padding: 6px 14px;
    border: 1px solid #c4c4c4;
    border-radius: 4px;
    background: #fafafa;
}}
QPushButton:hover {{ background: #f0f0f0; }}
QPushButton:disabled {{ color: #9a9a9a; background: #f5f5f5; }}
QPushButton:default {{
    background: {EATON_BLUE};
    color: #ffffff;
    border: 1px solid {EATON_BLUE_DARK};
}}
QPushButton:default:hover {{ background: {EATON_BLUE_DARK}; }}
QHeaderView::section {{
    background: {EATON_BLUE};
    color: #ffffff;
    padding: 4px 6px;
    border: none;
}}
QTableWidget {{ gridline-color: #e6e6e6; }}
"""
