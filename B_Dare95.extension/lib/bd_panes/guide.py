# -*- coding: utf-8 -*-
"""Example pane: the B-Dare95 Notion user guide, docked in Revit.

Tested working (Dec 2026). Not in PANES right now, so Revit doesn't register
it; copy this file to start a new pane. Every setting is listed below, with
the defaults of the ones left out.
"""

# Fixed id: Revit remembers where the user docked the pane by it.
# A NEW pane needs a NEW one (Python: str(uuid.uuid4())).
PANE_ID = "6f3b2c1e-8d4a-4b7e-9c55-b95d0c9e1a42"

TITLE = "B-Dare95 User Guide"               # pane title in Revit

# What it shows, one of the two:
URL = "https://bdare95userguide.notion.site/B-Dare95-User-Guide-bd47c405234640869ce2fbbf9e1204ff"
# FOLDER = os.path.join(os.path.dirname(__file__), "my_pane_web")   # a local page
# PAGE = "index.html"                                               # its start page (default index.html)

# Sites that open inside the pane; any other link opens in the default web browser.
# Leave out = every site stays in the pane (web URL) / only the local page stays (FOLDER).
ALLOWED_HOSTS = ("notion.site", "notion.so")

TOOLBAR = True        # back / forward / start page / reload / open in browser (default True)
DOCK = "tabbed"       # first place only: tabbed (behind the Project Browser, default), left, right,
                      # top, bottom, floating. Afterwards Revit remembers where the user put it


# Revit link (leave out when the page doesn't talk to Revit, as here). Runs inside
# Revit's API context, so it may read the model and start transactions:
#
# def on_message(pane, msg, uiapp):
#     """msg = what the page sent: window.chrome.webview.postMessage(JSON.stringify({...}))"""
#     if msg.get("type") == "ready":
#         doc = uiapp.ActiveUIDocument.Document
#         pane.post({"type": "model", "title": doc.Title})    # page: chrome.webview.addEventListener("message", ...)
