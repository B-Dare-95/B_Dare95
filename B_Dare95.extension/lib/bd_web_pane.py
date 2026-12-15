# -*- coding: utf-8 -*-
"""Web panes: Revit dockable panes that show a web page (WebView2).

One engine for every docked web tool in B-Dare95. A pane is a short
definition file in lib/bd_panes/ (see bd_panes/guide.py for a working
example); this module does the rest: registering it with Revit, the browser
control, the optional toolbar, links, and the two-way link with Revit.

ADDING A PANE
    1. Copy lib/bd_panes/guide.py to lib/bd_panes/<name>.py and edit it:
       a NEW pane id (GUID), title, a web address (URL) or a local folder
       (FOLDER + PAGE), which sites may open inside it, toolbar, first dock.
    2. Add "<name>" to PANES below.
    3. The tool's button:   import bd_web_pane
                            bd_web_pane.toggle_or_alert(__revit__, "<name>")
    4. Restart Revit once. Revit only accepts new panes while it starts, so
       startup.py calls register_all() and a button can only show / hide.

TALKING TO REVIT (optional, local pages mostly)
    Page -> Python:  window.chrome.webview.postMessage(JSON.stringify({type: "...", ...}))
                     The definition's on_message(pane, msg, uiapp) runs inside
                     Revit's API context (queued ExternalEvent), so it may start
                     transactions. An exception goes to the page as
                     {type: "error", text: "..."}.
    Python -> page:  pane.post({"type": "...", ...})  from on_message, or from a
                     button via bd_web_pane.get("<name>").post(...)
                     Page side: window.chrome.webview.addEventListener("message", e => e.data)
                     Messages sent before the page is ready wait and go out once it loads.

WHY THE BROWSER IS REBUILT
    Revit moves a pane's content to another window when the pane is docked,
    undocked, hidden or another model becomes active, and a browser control
    does not survive that move. So the browser is built when the content
    appears (Loaded) and thrown away when it disappears (Unloaded). The last
    page is reopened, so the user lands where they left off. A local page that
    keeps state should keep it in Python (or send it again on "ready").

LIMITS
    - A new pane (or a changed id) needs one Revit restart.
    - After a pyRevit Reload, registered panes keep the code they started
      with until Revit restarts.
"""

import os
import json

import clr
clr.AddReference("System")
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System import Guid, Uri
from System.Collections.Generic import List
from System.Diagnostics import Process, ProcessStartInfo
from System.Windows import RoutedEventHandler, Visibility
from System.Windows.Markup import XamlReader

from Autodesk.Revit.UI import (DockablePane, DockablePaneId, DockablePanes,
                               DockablePaneState, DockPosition,
                               ExternalEvent, IDockablePaneProvider,
                               IExternalEventHandler)


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
# Panes registered at Revit start: file names in lib/bd_panes/, without .py.
# guide.py is the working example, kept off the list (no button opens it).
PANES = []

_ENV_KEY = "BD_WEB_PANES"                    # name -> WebPane, kept for the whole session
_DATA_ROOT = os.path.join(os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP", ""),
                          "B_Dare95", "WebPanes")   # one browser profile per pane (cache, settings)
_DOCK = {"left": DockPosition.Left, "right": DockPosition.Right, "top": DockPosition.Top,
         "bottom": DockPosition.Bottom, "floating": DockPosition.Floating, "tabbed": DockPosition.Tabbed}

# Carbon theme: optional toolbar on top, the page below
_XAML = u"""
<Grid xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
      xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
      Background="#161616">
    <Grid.Resources>
        <Style x:Key="Tb" TargetType="Button">
            <Setter Property="Foreground" Value="#F4F4F4"/>
            <Setter Property="Background" Value="#393939"/>
            <Setter Property="FontFamily" Value="Segoe MDL2 Assets"/>
            <Setter Property="FontSize" Value="12"/>
            <Setter Property="Width" Value="28"/>
            <Setter Property="Height" Value="26"/>
            <Setter Property="Margin" Value="0,0,4,0"/>
            <Setter Property="Cursor" Value="Hand"/>
            <Setter Property="Template">
                <Setter.Value>
                    <ControlTemplate TargetType="Button">
                        <Border x:Name="Bd" Background="{TemplateBinding Background}" CornerRadius="4">
                            <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center"/>
                        </Border>
                        <ControlTemplate.Triggers>
                            <Trigger Property="IsMouseOver" Value="True">
                                <Setter TargetName="Bd" Property="Background" Value="#474747"/>
                            </Trigger>
                            <Trigger Property="IsEnabled" Value="False">
                                <Setter Property="Foreground" Value="#6F6F6F"/>
                            </Trigger>
                        </ControlTemplate.Triggers>
                    </ControlTemplate>
                </Setter.Value>
            </Setter>
        </Style>
    </Grid.Resources>
    <Grid.RowDefinitions>
        <RowDefinition Height="Auto"/>
        <RowDefinition Height="*"/>
    </Grid.RowDefinitions>
    <Border x:Name="Toolbar" Background="#262626" Padding="6,5">
        <DockPanel LastChildFill="True">
            <Button x:Name="BtnBack" Style="{StaticResource Tb}" Content="&#xE72B;" ToolTip="Back" IsEnabled="False"/>
            <Button x:Name="BtnForward" Style="{StaticResource Tb}" Content="&#xE72A;" ToolTip="Forward" IsEnabled="False"/>
            <Button x:Name="BtnHome" Style="{StaticResource Tb}" Content="&#xE80F;" ToolTip="Start page"/>
            <Button x:Name="BtnReload" Style="{StaticResource Tb}" Content="&#xE72C;" ToolTip="Reload"/>
            <Button x:Name="BtnBrowser" Style="{StaticResource Tb}" Content="&#xE8A7;" ToolTip="Open this page in your web browser"
                    DockPanel.Dock="Right" Margin="0"/>
            <TextBlock x:Name="Status" Foreground="#A8A8A8" FontFamily="Segoe UI" FontSize="11"
                       VerticalAlignment="Center" Margin="6,0" TextTrimming="CharacterEllipsis"/>
        </DockPanel>
    </Border>
    <Grid x:Name="WebHost" Grid.Row="1" Background="White"/>
    <TextBlock x:Name="Message" Grid.Row="1" Visibility="Collapsed" Margin="16" TextWrapping="Wrap"
               Foreground="#F4F4F4" FontFamily="Segoe UI" FontSize="12"/>
</Grid>
"""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _log(text):
    try:
        from pyrevit import script
        script.get_logger().debug("web pane: {0}".format(text))
    except Exception:
        pass


def _open_external(url):
    """Open a page in the default web browser."""
    psi = ProcessStartInfo(url)
    psi.UseShellExecute = True
    Process.Start(psi)


def _is_web(url):
    return url.lower().startswith(("http://", "https://"))


_TYPES = {}


def _webview_types():
    """WebView2 ships with pyRevit (its bin folder). None when it can't load."""
    if "wv" not in _TYPES:
        try:
            clr.AddReference("Microsoft.Web.WebView2.Wpf")
            clr.AddReference("Microsoft.Web.WebView2.Core")
            from Microsoft.Web.WebView2.Wpf import WebView2, CoreWebView2CreationProperties
            from Microsoft.Web.WebView2.Core import CoreWebView2HostResourceAccessKind
            _TYPES["wv"] = (WebView2, CoreWebView2CreationProperties, CoreWebView2HostResourceAccessKind)
        except Exception as err:
            _log("WebView2 not available: {0}".format(err))
            _TYPES["wv"] = None
    return _TYPES["wv"]


def _registry():
    """name -> WebPane for this Revit session (outlives a pyRevit Reload)."""
    from pyrevit.coreutils import envvars
    reg = envvars.get_pyrevit_env_var(_ENV_KEY)
    if reg is None:
        reg = {}
        envvars.set_pyrevit_env_var(_ENV_KEY, reg)
    return reg


def _definition(name):
    """The pane's definition module, lib/bd_panes/<name>.py."""
    module = __import__("bd_panes." + name)
    return getattr(module, name)


# ---------------------------------------------------------------------------
# Revit link: queued work inside the API context
# ---------------------------------------------------------------------------
class _PaneEventHandler(IExternalEventHandler):
    """Page messages arrive outside Revit's API context. Raise() hands the work to
    Revit, which calls Execute() when idle. A queue: Revit may fold several
    Raise() calls into one Execute()."""

    def __init__(self, pane):
        self.pane = pane
        self.queue = []

    def Execute(self, uiapp):
        pending, self.queue = self.queue, []
        for action in pending:
            try:
                action(uiapp)
            except Exception as err:
                _log("{0}: {1}".format(self.pane.name, err))
                self.pane.post({"type": "error", "text": u"{0}".format(err)})

    def GetName(self):
        return "B95 Web Pane: " + self.pane.name


class _PaneProvider(IDockablePaneProvider):
    """Tells Revit what the pane shows and where it first appears."""

    def __init__(self, element, dock):
        self.element = element
        self.dock = dock

    def SetupDockablePane(self, data):
        data.FrameworkElement = self.element
        data.VisibleByDefault = False            # shown by the tool's button
        state = DockablePaneState()              # first time only: afterwards Revit remembers
        state.DockPosition = _DOCK.get(self.dock, DockPosition.Tabbed)
        if state.DockPosition == DockPosition.Tabbed:
            state.TabBehind = DockablePanes.BuiltInDockablePanes.ProjectBrowser
        data.InitialState = state


# ---------------------------------------------------------------------------
# The pane
# ---------------------------------------------------------------------------
class WebPane(object):
    """One registered pane: its content, browser and Revit link."""

    def __init__(self, name, defn):
        self.name = name
        self.defn = defn
        self.title = getattr(defn, "TITLE", name)
        self.pane_id = DockablePaneId(Guid(defn.PANE_ID))
        folder = getattr(defn, "FOLDER", None)
        self.host = None                         # virtual host of a local folder
        if folder:
            self.folder = folder
            self.host = "b95-{0}.pane".format(name.lower().replace("_", "-"))
            self.home = "https://{0}/{1}".format(self.host, getattr(defn, "PAGE", "index.html"))
        else:
            self.home = defn.URL
        self.allowed = tuple(h.lower() for h in (getattr(defn, "ALLOWED_HOSTS", None) or ()))
        self.url = self.home
        self.web = None
        self.outbox = []                         # posts waiting for the page to be ready
        self.loaded = False
        self.handler = self.event = None
        if getattr(defn, "on_message", None):    # created now: startup runs in Revit's API context
            self.handler = _PaneEventHandler(self)
            self.event = ExternalEvent.Create(self.handler)
        self.root = self._build_root()
        self.provider = _PaneProvider(self.root, getattr(defn, "DOCK", "tabbed"))

    # ------------------------------------------------------------ public
    def post(self, msg):
        """Send a message (dict) to the page. Waits for the page when it isn't loaded yet."""
        core = self.web.CoreWebView2 if self.web is not None else None
        if core is None or not self.loaded:
            self.outbox.append(msg)
            return
        core.PostWebMessageAsJson(json.dumps(msg, ensure_ascii=False))

    def run_in_revit(self, action):
        """Queue action(uiapp) to run inside Revit's API context."""
        if self.event is None:
            raise Exception(u"Pane '{0}' has no on_message, so no Revit link.".format(self.name))
        self.handler.queue.append(action)
        self.event.Raise()

    def go_home(self):
        self.url = self.home
        if self.web is not None:
            self.web.Source = Uri(self.home)

    # ------------------------------------------------------------ content
    def _find(self, name):
        return self.root.FindName(name)

    def _build_root(self):
        root = XamlReader.Parse(_XAML)
        self.root = root
        if not getattr(self.defn, "TOOLBAR", True):
            root.FindName("Toolbar").Visibility = Visibility.Collapsed
        if self.host:                            # a local page only lives inside Revit: no "open in browser"
            root.FindName("BtnBrowser").Visibility = Visibility.Collapsed
        root.Loaded += RoutedEventHandler(lambda s, a: self._create())
        root.Unloaded += RoutedEventHandler(lambda s, a: self._destroy())
        root.FindName("BtnBack").Click += RoutedEventHandler(lambda s, a: self._nav("back"))
        root.FindName("BtnForward").Click += RoutedEventHandler(lambda s, a: self._nav("forward"))
        root.FindName("BtnHome").Click += RoutedEventHandler(lambda s, a: self.go_home())
        root.FindName("BtnReload").Click += RoutedEventHandler(lambda s, a: self._reload())
        root.FindName("BtnBrowser").Click += RoutedEventHandler(lambda s, a: self._to_browser())
        return root

    def _status(self, text):
        self._find("Status").Text = text

    def _message(self, text):
        """Text instead of the page (WebView2 missing or failed)."""
        msg = self._find("Message")
        msg.Text = text
        msg.Visibility = Visibility.Visible if text else Visibility.Collapsed

    def _stays(self, url):
        """True when a link opens inside the pane, False = the default web browser."""
        if not _is_web(url):                     # about:blank, data:... belong to the page
            return True
        try:
            host = Uri(url).Host.lower()
        except Exception:
            return False
        if self.host and host == self.host:
            return True
        if not self.allowed:
            return self.host is None             # web pane with no list: every site stays
        return any(host == h or host.endswith("." + h) for h in self.allowed)

    # ------------------------------------------------------------ browser life cycle
    def _create(self):
        if self.web is not None:
            return
        types = _webview_types()
        hint = u" Use the button at the top right to open it in your web browser." if self.host is None else u""
        if types is None:
            self._message(u"This pane needs WebView2, which this pyRevit version doesn't have." + hint)
            return
        WebView2, CreationProperties, AccessKind = types
        try:
            data = os.path.join(_DATA_ROOT, self.name)
            if not os.path.isdir(data):
                os.makedirs(data)
            props = CreationProperties()
            props.UserDataFolder = data          # default = next to Revit.exe, not writable
            web = WebView2()
            web.CreationProperties = props
            web.CoreWebView2InitializationCompleted += self._on_ready
            web.NavigationStarting += self._on_nav_start
            web.NavigationCompleted += self._on_nav_done
            self._find("WebHost").Children.Add(web)
            self.web = web
            self.loaded = False
            self._message(u"")
            self._status(u"Loading...")
            if self.host:                        # local folder: map it first, then open the page
                web.EnsureCoreWebView2Async(None)
            else:
                web.Source = Uri(self.url)       # starts the browser and opens the last page
        except Exception as err:
            _log("{0}: create failed: {1}".format(self.name, err))
            self._message(u"This pane could not open." + hint)

    def _destroy(self):
        web = self.web
        if web is None:
            return
        self.web = None
        self.loaded = False
        try:
            if web.Source is not None and web.Source.AbsoluteUri != "about:blank":
                self.url = web.Source.AbsoluteUri    # reopened on the next Loaded
        except Exception:
            pass
        try:
            self._find("WebHost").Children.Remove(web)
            web.Dispose()
        except Exception as err:
            _log("{0}: dispose failed: {1}".format(self.name, err))
        self._sync_buttons()

    def _on_ready(self, sender, args):
        if not args.IsSuccess:
            _log("{0}: init failed: {1}".format(self.name, args.InitializationException))
            self._message(u"This pane could not open. Check that the Microsoft Edge WebView2 Runtime is installed.")
            return
        core = sender.CoreWebView2
        core.NewWindowRequested += self._on_new_window
        core.HistoryChanged += lambda s, a: self._sync_buttons()
        core.WebMessageReceived += self._on_web_message
        if self.host:
            AccessKind = _webview_types()[2]
            core.SetVirtualHostNameToFolderMapping(self.host, self.folder, AccessKind.Allow)
            core.Navigate(self.url)

    def _on_nav_start(self, sender, args):
        if not self._stays(args.Uri):            # a link out: open it in the browser instead
            args.Cancel = True
            _open_external(args.Uri)
            return
        self.loaded = False
        self._status(u"Loading...")

    def _on_nav_done(self, sender, args):
        self._status(u"" if args.IsSuccess else u"Page didn't load. Check your connection, then Reload.")
        try:
            self.url = sender.Source.AbsoluteUri
        except Exception:
            pass
        self._sync_buttons()
        if args.IsSuccess:
            self.loaded = True
            pending, self.outbox = self.outbox, []
            for msg in pending:
                self.post(msg)

    def _on_new_window(self, sender, args):
        """Links meant for a new tab: allowed ones open in the pane, the rest in the browser."""
        args.Handled = True
        if self._stays(args.Uri):
            sender.Navigate(args.Uri)
        else:
            _open_external(args.Uri)

    def _on_web_message(self, sender, args):
        """Page -> Python. Runs the definition's on_message inside Revit's API context."""
        try:
            msg = json.loads(args.TryGetWebMessageAsString())
        except Exception:
            try:
                msg = json.loads(args.WebMessageAsJson)
            except Exception as err:
                _log("{0}: unreadable message: {1}".format(self.name, err))
                return
        if self.event is None:
            return
        on_message = self.defn.on_message
        self.run_in_revit(lambda uiapp, m=msg: on_message(self, m, uiapp))

    # ------------------------------------------------------------ toolbar
    def _sync_buttons(self):
        web = self.web
        ready = web is not None and web.CoreWebView2 is not None
        self._find("BtnBack").IsEnabled = ready and web.CanGoBack
        self._find("BtnForward").IsEnabled = ready and web.CanGoForward

    def _nav(self, way):
        web = self.web
        if web is None:
            return
        if way == "back" and web.CanGoBack:
            web.GoBack()
        elif way == "forward" and web.CanGoForward:
            web.GoForward()

    def _reload(self):
        if self.web is not None and self.web.CoreWebView2 is not None:
            self.web.Reload()
        else:                                    # failed before: try a fresh browser
            self._destroy()
            self._create()

    def _to_browser(self):
        url = self.url
        try:
            if self.web is not None and self.web.Source is not None:
                url = self.web.Source.AbsoluteUri
        except Exception:
            pass
        if _is_web(url) and not (self.host and Uri(url).Host.lower() == self.host):
            _open_external(url)                  # local pages only live inside Revit


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def register(uiapp, name):
    """Register one pane from lib/bd_panes/<name>.py. Only works while Revit starts.
    Already registered (pyRevit Reload) = left as it is. Returns True when added now."""
    defn = _definition(name)
    pane_id = DockablePaneId(Guid(defn.PANE_ID))
    if DockablePane.PaneIsRegistered(pane_id):
        return False
    pane = WebPane(name, defn)
    uiapp.RegisterDockablePane(pane_id, pane.title, pane.provider)
    reg = _registry()
    reg[name] = pane                             # keeps the Python objects alive for the session
    holder = List[object]()                      # .NET-side references too, like the other startup modules
    holder.Add(pane.provider)
    holder.Add(pane.root)
    reg["_holder_" + name] = holder
    return True


def register_all(uiapp):
    """Register every pane in PANES. Called once from startup.py; one failing pane doesn't stop the rest."""
    for name in PANES:
        try:
            register(uiapp, name)
        except Exception as err:
            _log("{0}: register failed: {1}".format(name, err))


def get(name):
    """The WebPane of a registered pane (to post messages), or None."""
    try:
        return _registry().get(name)
    except Exception:
        return None


def _dockable(uiapp, name):
    pane_id = DockablePaneId(Guid(_definition(name).PANE_ID))
    if not DockablePane.PaneIsRegistered(pane_id):
        return None
    return uiapp.GetDockablePane(pane_id)


def show(uiapp, name):
    """Show the pane. False = not registered (not in PANES, or Revit needs a restart)."""
    pane = _dockable(uiapp, name)
    if pane is None:
        return False
    pane.Show()
    return True


def hide(uiapp, name):
    pane = _dockable(uiapp, name)
    if pane is None:
        return False
    pane.Hide()
    return True


def toggle(uiapp, name):
    """Show the pane, or hide it when it is showing. False = not registered."""
    pane = _dockable(uiapp, name)
    if pane is None:
        return False
    pane.Hide() if pane.IsShown() else pane.Show()
    return True


def toggle_or_alert(uiapp, name):
    """toggle(), with a TaskDialog when the pane isn't registered yet. For tool buttons."""
    if toggle(uiapp, name):
        return True
    from Autodesk.Revit.UI import TaskDialog
    td = TaskDialog(getattr(_definition(name), "TITLE", name))
    try:
        td.TitleAutoPrefix = False
    except Exception:
        pass
    if name in PANES:
        td.MainInstruction = (u"This pane is added when Revit starts. "
                              u"Close and reopen Revit once, then click the button again.")
    else:                                        # a developer slip: definition exists, not on the list
        td.MainInstruction = u"Pane '{0}' is not in PANES in lib/bd_web_pane.py.".format(name)
    td.Show()
    return False
