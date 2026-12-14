# -*- coding: utf-8 -*-
"""bd_ui - small WPF building blocks shared by B-Dare95 windows.

The pieces every window used to build by hand: a styled line of text, a
fixed-width table cell, a status chip, the coloured message bar, the search
box placeholder, and the session slot that keeps a modeless window alive
between runs.

Usage in a button script:

    import bd_ui

    row.Children.Add(bd_ui.text(u"Level 01", 12, "#A8A8A8"))
    row.Children.Add(bd_ui.fixed(pin_box, 60, center=True))
    wrap.Children.Add(bd_ui.chip(u"Loaded", "#0E2A18", "#A7F0BA"))
    bd_ui.show_message(ui["bdMsg"], ui["tbMsg"], u"Nothing selected.", "error")
    bd_ui.watch_search(ui["txtSearch"], ui["tbPlaceholder"], on_text)

Colours are hex strings (or anything bd_core.brush() reads), so the IBM
Carbon values can be passed straight from a tool's constants.

Rules for this file (it reaches every user on the next auto-update):
- IronPython 2.7 only: no f-strings, no nonlocal, u"..." for \\u escapes.
- Defaults match how the tools looked before they moved here. Change a
  default only if every tool using it still looks the same; add a keyword
  instead when in doubt.

Author: Mohamed Bedair
"""

import clr
clr.AddReference("PresentationCore")
clr.AddReference("PresentationFramework")
clr.AddReference("WindowsBase")

from System.Windows import (CornerRadius, FontWeights, HorizontalAlignment, Thickness,
                            TextTrimming, TextWrapping, VerticalAlignment, Visibility)
from System.Windows.Controls import Border, TextBlock, TextChangedEventHandler
from System.Windows.Media import Brush

import bd_core as bd

# IBM Carbon (same values as lib/bd_theme.xaml)
TEXT = "#F4F4F4"
SUBTEXT = "#A8A8A8"
MUTED = "#8D8D8D"

# Message bar colours: (background, text)
MESSAGE_COLORS = {
    "error": ("#3A1416", "#FFB3B8"),
    "warn": ("#3A2E06", "#FDDC69"),
    "info": ("#262626", "#A8A8A8"),
    "ok": ("#0E2A18", "#A7F0BA"),
}


def _paint(value):
    """A Brush as it is, anything else through bd_core.brush()."""
    if isinstance(value, Brush):
        return value
    return bd.brush(value)


def _thickness(value):
    """Thickness from a number, a 4-tuple (left, top, right, bottom) or a Thickness."""
    if value is None or isinstance(value, Thickness):
        return value
    if isinstance(value, (int, float)):
        return Thickness(value)
    left, top, right, bottom = value
    return Thickness(left, top, right, bottom)


# =============================================================================
# TEXT
# =============================================================================
def text(value, size=12, color=TEXT, bold=False, trim=True, wrap=False, margin=None):
    """A TextBlock, vertically centred.

    trim=True cuts long text with "..." (one line); wrap=True wraps it onto
    more lines instead (wrap wins when both are set). margin: number,
    (left, top, right, bottom) or Thickness."""
    block = TextBlock()
    if value is None:
        value = u""
    elif not hasattr(value, "strip"):
        value = u"{0}".format(value)
    block.Text = value
    block.FontSize = size
    if color is not None:
        block.Foreground = _paint(color)
    block.VerticalAlignment = VerticalAlignment.Center
    if wrap:
        block.TextWrapping = TextWrapping.Wrap
    elif trim:
        block.TextTrimming = TextTrimming.CharacterEllipsis
    if bold:
        block.FontWeight = FontWeights.SemiBold
    if margin is not None:
        block.Margin = _thickness(margin)
    return block


# =============================================================================
# TABLE CELLS AND CHIPS
# =============================================================================
def fixed(child, width, center=False, gap=8):
    """A fixed-width cell for table-like rows: a Border `width` wide with
    `gap` px to its left, holding child (None gives an empty cell).
    center=True also centres the child horizontally."""
    holder = Border()
    holder.Width = width
    holder.Margin = Thickness(gap, 0, 0, 0)
    holder.VerticalAlignment = VerticalAlignment.Center
    if child is not None:
        if center:
            try:
                child.HorizontalAlignment = HorizontalAlignment.Center
            except Exception:
                pass
        holder.Child = child
    return holder


def chip(label, back, fore, size=11, bold=False, radius=6, padding=(8, 1, 8, 2),
         margin=(0, 0, 6, 4), center=False):
    """A small rounded status label. Returns the Border; its TextBlock is
    border.Child (change .Text there to update the chip later).
    center=True centres the chip vertically in its row."""
    border = Border()
    border.Background = _paint(back)
    border.CornerRadius = CornerRadius(radius)
    border.Padding = _thickness(padding)
    border.Margin = _thickness(margin)
    if center:
        border.VerticalAlignment = VerticalAlignment.Center
    border.Child = text(label, size, fore, bold)
    return border


# =============================================================================
# MESSAGE BAR
# =============================================================================
def show_message(border, block, message, kind="info", colors=None):
    """Fill the coloured message strip of a window (a Border holding a
    TextBlock, both from the ui.xaml). An empty message hides it.
    kind: "error", "warn", "info" or "ok". colors: a tool's own
    {kind: (background, text)} map when it differs from MESSAGE_COLORS."""
    if not message:
        border.Visibility = Visibility.Collapsed
        return
    back, fore = (colors or MESSAGE_COLORS).get(kind) or MESSAGE_COLORS["info"]
    border.Background = _paint(back)
    block.Foreground = _paint(fore)
    block.Text = message
    border.Visibility = Visibility.Visible


# =============================================================================
# SEARCH BOX
# =============================================================================
def watch_search(textbox, placeholder, on_change=None):
    """Hide the placeholder TextBlock laid over textbox while it has text,
    and call on_change(text) every time the text changes."""
    def changed(sender, args):
        value = textbox.Text or u""
        if placeholder is not None:
            placeholder.Visibility = Visibility.Collapsed if value else Visibility.Visible
        if on_change is not None:
            on_change(value)

    textbox.TextChanged += TextChangedEventHandler(changed)
    if placeholder is not None:
        placeholder.Visibility = Visibility.Collapsed if textbox.Text else Visibility.Visible
    return changed


# =============================================================================
# SESSIONS (modeless windows that survive between runs)
# =============================================================================
def get_session(key):
    """What set_session stored under key in this Revit session, or None."""
    try:
        from pyrevit.coreutils import envvars
        return envvars.get_pyrevit_env_var(key)
    except Exception:
        return None


def set_session(key, value):
    """Store value under key for the rest of this Revit session (None clears
    it). Returns False when pyRevit couldn't store it."""
    try:
        from pyrevit.coreutils import envvars
        envvars.set_pyrevit_env_var(key, value)
        return True
    except Exception:
        return False
