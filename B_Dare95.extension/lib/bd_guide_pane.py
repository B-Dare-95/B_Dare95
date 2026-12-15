# -*- coding: utf-8 -*-
"""Docked User Guide: the B-Dare95 Notion user guide in a Revit dockable pane.

Revit only accepts a new dockable pane while it starts (no model open), so
startup.py calls register() once per session and the Guide Pane button calls
toggle() to show / hide it.

The page is a WebView2 (the same browser control Clash Detective uses, shipped
with pyRevit). Revit moves a pane's content between windows when it is docked,
undocked or another model becomes active, and a browser control does not
survive that move. So the browser is built when the pane's content appears
(Loaded) and thrown away when it disappears (Unloaded); the last page is
remembered and reopened, so the user lands where they left off.

Links to other sites open in the default web browser, not in the pane.
"""

import os

import clr
clr.AddReference("System")
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System import Guid, Uri, EventHandler
from System.Collections.Generic import List
from System.Diagnostics import Process, ProcessStartInfo
from System.Windows import RoutedEventHandler, Visibility
from System.Windows.Markup import XamlReader

from Autodesk.Revit.UI import (DockablePane, DockablePaneId, DockablePanes,
                               DockablePaneState, DockPosition,
                               IDockablePaneProvider)


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
PANE_GUID = "6f3b2c1e-8d4a-4b7e-9c55-b95d0c9e1a42"     # fixed: Revit remembers the pane's place by it
PANE_TITLE = "B-Dare95 User Guide"
HOME_URL = "https://bdare95userguide.notion.site/B-Dare95-User-Guide-bd47c405234640869ce2fbbf9e1204ff"
GUIDE_HOSTS = ("notion.site", "notion.so")              # links to these stay in the pane, others go to the browser
# Browser profile (cache, settings). Kept between sessions so the guide opens fast
DATA_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP", ""), "B_Dare95", "GuidePane")
_ENV_KEY = "BD_GUIDE_PANE"                              # keeps the pane objects alive for the session

# Carbon theme: toolbar on top, the page below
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
    <Border Background="#262626" Padding="6,5">
        <DockPanel LastChildFill="True">
            <Button x:Name="BtnBack" Style="{StaticResource Tb}" Content="&#xE72B;" ToolTip="Back" IsEnabled="False"/>
            <Button x:Name="BtnForward" Style="{StaticResource Tb}" Content="&#xE72A;" ToolTip="Forward" IsEnabled="False"/>
            <Button x:Name="BtnHome" Style="{StaticResource Tb}" Content="&#xE80F;" ToolTip="Guide home"/>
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

_state = {"root": None, "web": None, "url": HOME_URL, "types": None}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _pane_id():
    return DockablePaneId(Guid(PANE_GUID))


def _find(name):
    return _state["root"].FindName(name)


def _log(text):
    try:
        from pyrevit import script
        script.get_logger().debug("guide pane: {0}".format(text))
    except Exception:
        pass


def _open_external(url):
    """Open a page in the default web browser."""
    psi = ProcessStartInfo(url)
    psi.UseShellExecute = True
    Process.Start(psi)


def _is_web(url):
    return url.lower().startswith(("http://", "https://"))


def _is_guide(url):
    """True for a page of the guide itself (stays in the pane). Not web pages (about:blank...) count as guide."""
    if not _is_web(url):
        return True
    try:
        host = Uri(url).Host.lower()
    except Exception:
        return False
    return any(host == h or host.endswith("." + h) for h in GUIDE_HOSTS)


def _status(text):
    _find("Status").Text = text


def _message(text):
    """Show a message instead of the page (WebView2 missing or failed)."""
    msg = _find("Message")
    msg.Text = text
    msg.Visibility = Visibility.Visible if text else Visibility.Collapsed


def _webview_types():
    """WebView2 ships with pyRevit (its bin folder). None when it can't load."""
    if _state["types"] is None:
        try:
            clr.AddReference("Microsoft.Web.WebView2.Wpf")
            clr.AddReference("Microsoft.Web.WebView2.Core")
            from Microsoft.Web.WebView2.Wpf import WebView2, CoreWebView2CreationProperties
            _state["types"] = (WebView2, CoreWebView2CreationProperties)
        except Exception as err:
            _log("WebView2 not available: {0}".format(err))
            _state["types"] = False
    return _state["types"] or None


# ---------------------------------------------------------------------------
# Browser life cycle: built on Loaded, thrown away on Unloaded
# ---------------------------------------------------------------------------
def _sync_buttons():
    web = _state["web"]
    ready = web is not None and web.CoreWebView2 is not None
    _find("BtnBack").IsEnabled = ready and web.CanGoBack
    _find("BtnForward").IsEnabled = ready and web.CanGoForward


def _create():
    if _state["web"] is not None:
        return
    types = _webview_types()
    if types is None:
        _message(u"The docked guide needs WebView2, which this pyRevit version doesn't have. "
                 u"Use the button at the top right to open the guide in your web browser.")
        return
    WebView2, CreationProperties = types
    try:
        if not os.path.isdir(DATA_DIR):
            os.makedirs(DATA_DIR)
        props = CreationProperties()
        props.UserDataFolder = DATA_DIR          # default = next to Revit.exe, not writable
        web = WebView2()
        web.CreationProperties = props
        web.CoreWebView2InitializationCompleted += _on_ready
        web.NavigationStarting += _on_nav_start
        web.NavigationCompleted += _on_nav_done
        _find("WebHost").Children.Add(web)
        _state["web"] = web
        _message(u"")
        _status(u"Loading...")
        web.Source = Uri(_state["url"])          # starts the browser and opens the last page
    except Exception as err:
        _log("create failed: {0}".format(err))
        _message(u"The guide could not open here. Use the button at the top right to open it in your web browser.")


def _destroy():
    web = _state["web"]
    if web is None:
        return
    _state["web"] = None
    try:
        if web.Source is not None:
            _state["url"] = web.Source.AbsoluteUri    # reopened on the next Loaded
    except Exception:
        pass
    try:
        _find("WebHost").Children.Remove(web)
        web.Dispose()
    except Exception as err:
        _log("dispose failed: {0}".format(err))
    _sync_buttons()


def _on_ready(sender, args):
    if not args.IsSuccess:
        _log("init failed: {0}".format(args.InitializationException))
        _message(u"The guide could not open here. Check that the Microsoft Edge WebView2 Runtime is installed, "
                 u"or use the button at the top right to open the guide in your web browser.")
        return
    sender.CoreWebView2.NewWindowRequested += _on_new_window
    sender.CoreWebView2.HistoryChanged += lambda s, a: _sync_buttons()


def _on_nav_start(sender, args):
    if not _is_guide(args.Uri):                  # a link out of the guide: open it in the browser instead
        args.Cancel = True
        _open_external(args.Uri)
        return
    _status(u"Loading...")


def _on_nav_done(sender, args):
    _status(u"" if args.IsSuccess else u"Page didn't load. Check your connection, then Reload.")
    try:
        _state["url"] = sender.Source.AbsoluteUri
    except Exception:
        pass
    _sync_buttons()


def _on_new_window(sender, args):
    """Links meant for a new tab: guide pages open in the pane, the rest in the browser."""
    args.Handled = True
    if _is_guide(args.Uri):
        sender.Navigate(args.Uri)
    else:
        _open_external(args.Uri)


# ---------------------------------------------------------------------------
# Toolbar
# ---------------------------------------------------------------------------
def _on_back(sender, args):
    web = _state["web"]
    if web is not None and web.CanGoBack:
        web.GoBack()


def _on_forward(sender, args):
    web = _state["web"]
    if web is not None and web.CanGoForward:
        web.GoForward()


def _on_home(sender, args):
    _state["url"] = HOME_URL
    web = _state["web"]
    if web is not None:
        web.Source = Uri(HOME_URL)


def _on_reload(sender, args):
    web = _state["web"]
    if web is not None and web.CoreWebView2 is not None:
        web.Reload()
    else:                                        # failed before: try a fresh browser
        _destroy()
        _create()


def _on_browser(sender, args):
    web = _state["web"]
    url = _state["url"]
    try:
        if web is not None and web.Source is not None:
            url = web.Source.AbsoluteUri
    except Exception:
        pass
    _open_external(url)


# ---------------------------------------------------------------------------
# Revit pane
# ---------------------------------------------------------------------------
class _GuidePaneProvider(IDockablePaneProvider):
    """Tells Revit what the pane shows and where it first appears."""

    def __init__(self, element):
        self.element = element

    def SetupDockablePane(self, data):
        data.FrameworkElement = self.element
        data.VisibleByDefault = False            # shown with the Guide Pane button
        state = DockablePaneState()              # first time only: a tab behind the Project Browser.
        state.DockPosition = DockPosition.Tabbed     # after that Revit remembers where the user put it
        state.TabBehind = DockablePanes.BuiltInDockablePanes.ProjectBrowser
        data.InitialState = state


def _build_root():
    root = XamlReader.Parse(_XAML)
    _state["root"] = root
    root.Loaded += RoutedEventHandler(lambda s, a: _create())
    root.Unloaded += RoutedEventHandler(lambda s, a: _destroy())
    _find("BtnBack").Click += RoutedEventHandler(_on_back)
    _find("BtnForward").Click += RoutedEventHandler(_on_forward)
    _find("BtnHome").Click += RoutedEventHandler(_on_home)
    _find("BtnReload").Click += RoutedEventHandler(_on_reload)
    _find("BtnBrowser").Click += RoutedEventHandler(_on_browser)
    return root


def register(uiapp):
    """Add the pane to Revit. Call from startup.py (Revit only accepts new panes while it starts).
    Already registered (pyRevit reload) = left as it is: the pane keeps its content until Revit restarts."""
    pane_id = _pane_id()
    if DockablePane.PaneIsRegistered(pane_id):
        return False
    provider = _GuidePaneProvider(_build_root())
    uiapp.RegisterDockablePane(pane_id, PANE_TITLE, provider)
    try:                                         # keep the Python objects alive for the whole session
        from pyrevit.coreutils import envvars
        holder = List[object]()
        holder.Add(provider)
        holder.Add(provider.element)
        envvars.set_pyrevit_env_var(_ENV_KEY, holder)
    except Exception:
        pass
    return True


def toggle(uiapp):
    """Show the pane, or hide it when it is showing. False = not registered (Revit needs a restart)."""
    pane_id = _pane_id()
    if not DockablePane.PaneIsRegistered(pane_id):
        return False
    pane = uiapp.GetDockablePane(pane_id)
    if pane.IsShown():
        pane.Hide()
    else:
        pane.Show()
    return True
