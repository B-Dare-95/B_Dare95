# -*- coding: utf-8 -*-
# Auto Dimension - modal dialog (IBM Carbon theme, XamlReader + PushFrame).

from __future__ import division

import copy

import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")
clr.AddReference("System.Xml")

from System import EventHandler
from System.Windows import (CornerRadius, FontWeights, HorizontalAlignment,
                            RoutedEventHandler, TextWrapping, Thickness,
                            Visibility)
from System.Windows.Controls import (Border, CheckBox, ListBoxItem, StackPanel,
                                     TextBlock)
from System.Windows.Markup import XamlReader
from System.Windows.Media import BrushConverter
from System.Windows.Threading import Dispatcher, DispatcherFrame

import gd_preview as gp
import gd_settings as gs

XAML = u"""
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Auto Dimension" Width="1180" Height="900" MinWidth="980" MinHeight="620"
        WindowStartupLocation="CenterScreen" Background="#161616"
        FontFamily="Segoe UI" FontSize="12" Foreground="#F4F4F4">
  <Window.Resources>
    <Style x:Key="Btn" TargetType="Button">
      <Setter Property="Foreground" Value="#F4F4F4"/>
      <Setter Property="Background" Value="#393939"/>
      <Setter Property="Padding" Value="14,6"/>
      <Setter Property="Margin" Value="6,0,0,0"/>
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="Button">
            <Border x:Name="B" Background="{TemplateBinding Background}" CornerRadius="4" Padding="{TemplateBinding Padding}">
              <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsMouseOver" Value="True">
                <Setter TargetName="B" Property="Opacity" Value="0.85"/>
              </Trigger>
              <Trigger Property="IsEnabled" Value="False">
                <Setter TargetName="B" Property="Opacity" Value="0.4"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
    <Style x:Key="Primary" TargetType="Button" BasedOn="{StaticResource Btn}">
      <Setter Property="Background" Value="#F1C21B"/>
      <Setter Property="Foreground" Value="#161616"/>
      <Setter Property="FontWeight" Value="SemiBold"/>
    </Style>
    <Style x:Key="Tgl" TargetType="ToggleButton">
      <Setter Property="Foreground" Value="#F4F4F4"/>
      <Setter Property="Margin" Value="0,0,4,0"/>
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="ToggleButton">
            <Border x:Name="B" Background="#393939" CornerRadius="4" Padding="8,6">
              <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsChecked" Value="True">
                <Setter TargetName="B" Property="Background" Value="#F1C21B"/>
                <Setter Property="Foreground" Value="#161616"/>
              </Trigger>
              <Trigger Property="IsEnabled" Value="False">
                <Setter TargetName="B" Property="Opacity" Value="0.4"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
    <Style TargetType="TextBox">
      <Setter Property="Background" Value="#393939"/>
      <Setter Property="Foreground" Value="#F4F4F4"/>
      <Setter Property="BorderBrush" Value="#525252"/>
      <Setter Property="CaretBrush" Value="#F4F4F4"/>
      <Setter Property="Padding" Value="6,4"/>
      <Setter Property="Height" Value="28"/>
      <Setter Property="VerticalContentAlignment" Value="Center"/>
    </Style>
    <Style TargetType="CheckBox">
      <Setter Property="Foreground" Value="#F4F4F4"/>
      <Setter Property="Margin" Value="0,3,14,3"/>
      <Setter Property="VerticalContentAlignment" Value="Center"/>
    </Style>
    <Style TargetType="ListBox">
      <Setter Property="Background" Value="#1E1E1E"/>
      <Setter Property="BorderThickness" Value="0"/>
      <Setter Property="Foreground" Value="#F4F4F4"/>
    </Style>
    <Style TargetType="ListBoxItem">
      <Setter Property="Foreground" Value="#F4F4F4"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="ListBoxItem">
            <Border x:Name="B" Background="Transparent" Padding="6,3" CornerRadius="3">
              <ContentPresenter/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsMouseOver" Value="True">
                <Setter TargetName="B" Property="Background" Value="#2E2E2E"/>
              </Trigger>
              <Trigger Property="IsSelected" Value="True">
                <Setter TargetName="B" Property="Background" Value="#393939"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
    <ControlTemplate x:Key="ComboToggle" TargetType="ToggleButton">
      <Border Background="#393939" BorderBrush="#525252" BorderThickness="1" CornerRadius="3">
        <Path HorizontalAlignment="Right" VerticalAlignment="Center" Margin="0,0,9,0"
              Data="M0,0 L8,0 L4,5 Z" Fill="#A8A8A8"/>
      </Border>
    </ControlTemplate>
    <Style TargetType="ComboBox">
      <Setter Property="Foreground" Value="#F4F4F4"/>
      <Setter Property="Height" Value="28"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="ComboBox">
            <Grid>
              <ToggleButton Template="{StaticResource ComboToggle}" Focusable="False" ClickMode="Press"
                            IsChecked="{Binding IsDropDownOpen, Mode=TwoWay, RelativeSource={RelativeSource TemplatedParent}}"/>
              <ContentPresenter IsHitTestVisible="False" Margin="8,0,26,0"
                                VerticalAlignment="Center" HorizontalAlignment="Left"
                                Content="{TemplateBinding SelectionBoxItem}"
                                ContentTemplate="{TemplateBinding SelectionBoxItemTemplate}"/>
              <Popup IsOpen="{TemplateBinding IsDropDownOpen}" Placement="Bottom"
                     AllowsTransparency="True" Focusable="False">
                <Border Background="#262626" BorderBrush="#525252" BorderThickness="1"
                        MinWidth="{TemplateBinding ActualWidth}" MaxHeight="280">
                  <ScrollViewer>
                    <ItemsPresenter/>
                  </ScrollViewer>
                </Border>
              </Popup>
            </Grid>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
    <Style TargetType="ComboBoxItem">
      <Setter Property="Foreground" Value="#F4F4F4"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="ComboBoxItem">
            <Border x:Name="B" Background="Transparent" Padding="8,5">
              <ContentPresenter/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsHighlighted" Value="True">
                <Setter TargetName="B" Property="Background" Value="#393939"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
    <Style x:Key="Cap" TargetType="TextBlock">
      <Setter Property="Foreground" Value="#A8A8A8"/>
      <Setter Property="FontSize" Value="11"/>
      <Setter Property="FontWeight" Value="SemiBold"/>
      <Setter Property="Margin" Value="0,12,0,6"/>
    </Style>
    <Style x:Key="Lbl" TargetType="TextBlock">
      <Setter Property="Foreground" Value="#C6C6C6"/>
      <Setter Property="Width" Value="170"/>
      <Setter Property="VerticalAlignment" Value="Center"/>
    </Style>
    <Style x:Key="Card" TargetType="Border">
      <Setter Property="Background" Value="#262626"/>
      <Setter Property="CornerRadius" Value="6"/>
      <Setter Property="Padding" Value="14"/>
    </Style>
  </Window.Resources>

  <Grid Margin="16">
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
      <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>

    <StackPanel Grid.Row="0" Margin="0,0,0,12">
      <TextBlock Text="Auto Dimension" FontSize="20" FontWeight="SemiBold"/>
      <TextBlock Text="Pick the views, check the dimension options, set each option, then Run."
                 Foreground="#A8A8A8" Margin="0,2,0,0"/>
    </StackPanel>

    <Grid Grid.Row="1">
      <Grid.ColumnDefinitions>
        <ColumnDefinition Width="300"/>
        <ColumnDefinition Width="340"/>
        <ColumnDefinition Width="*"/>
      </Grid.ColumnDefinitions>

      <Border Grid.Column="0" Style="{StaticResource Card}" Margin="0,0,10,0">
        <DockPanel>
          <StackPanel DockPanel.Dock="Top">
            <TextBlock Text="MODE" Style="{StaticResource Cap}" Margin="0,0,0,6"/>
            <UniformGrid Columns="2">
              <ToggleButton x:Name="tglByView" Style="{StaticResource Tgl}" Content="By view"/>
              <ToggleButton x:Name="tglByLine" Style="{StaticResource Tgl}" Content="By line"/>
            </UniformGrid>
            <TextBlock Text="VIEWS" Style="{StaticResource Cap}"/>
            <UniformGrid Columns="3">
              <ToggleButton x:Name="tglActive" Style="{StaticResource Tgl}" Content="Active view"/>
              <ToggleButton x:Name="tglViews" Style="{StaticResource Tgl}" Content="Pick views"/>
              <ToggleButton x:Name="tglSheets" Style="{StaticResource Tgl}" Content="Sheets"/>
            </UniformGrid>
            <TextBlock Text="Search" Foreground="#A8A8A8" Margin="0,12,0,4"/>
            <TextBox x:Name="txtViewSearch"/>
          </StackPanel>
          <TextBlock x:Name="txtViewCount" DockPanel.Dock="Bottom" Foreground="#A8A8A8" Margin="0,8,0,0"/>
          <ListBox x:Name="lstViews" Margin="0,8,0,0"/>
        </DockPanel>
      </Border>

      <Border Grid.Column="1" Style="{StaticResource Card}" Margin="0,0,10,0">
        <DockPanel x:Name="pnlOptions">
          <StackPanel DockPanel.Dock="Top">
            <TextBlock Text="DIMENSION OPTIONS" Style="{StaticResource Cap}" Margin="0,0,0,6"/>
            <TextBlock Text="Search" Foreground="#A8A8A8" Margin="0,0,0,4"/>
            <TextBox x:Name="txtOptSearch"/>
          </StackPanel>
          <StackPanel DockPanel.Dock="Bottom" Orientation="Horizontal" Margin="0,8,0,0">
            <Button x:Name="btnCheckAll" Style="{StaticResource Btn}" Content="Check all shown" Margin="0"/>
            <Button x:Name="btnUncheckAll" Style="{StaticResource Btn}" Content="Uncheck all"/>
          </StackPanel>
          <ListBox x:Name="lstOptions" Margin="0,8,0,0"/>
        </DockPanel>
      </Border>

      <Border Grid.Column="2" Style="{StaticResource Card}">
        <ScrollViewer VerticalScrollBarVisibility="Auto">
          <StackPanel Margin="0,0,8,0">
            <StackPanel x:Name="pnlOption">
              <TextBlock x:Name="txtOptTitle" FontSize="16" FontWeight="SemiBold" Text="Dimension Settings"/>
              <TextBlock x:Name="txtOptTip" Foreground="#A8A8A8" TextWrapping="Wrap" Margin="0,4,0,4"/>
              <DockPanel x:Name="rowBuildings" Margin="0,6,0,0">
                <TextBlock Text="Buildings" Style="{StaticResource Lbl}"/>
                <UniformGrid Columns="2" Width="300" HorizontalAlignment="Left">
                  <ToggleButton x:Name="tglOneBuilding" Style="{StaticResource Tgl}" Content="One building"/>
                  <ToggleButton x:Name="tglSepBuildings" Style="{StaticResource Tgl}" Content="Separate buildings"/>
                </UniformGrid>
              </DockPanel>
              <DockPanel x:Name="rowMerge" Margin="0,6,0,0">
                <TextBlock Text="Same building if closer than (m)" Style="{StaticResource Lbl}"/>
                <TextBox x:Name="txtMerge" ToolTip="Outlines closer than this count as one building, e.g. two halves split by an expansion joint."/>
              </DockPanel>
              <DockPanel x:Name="rowMinArea" Margin="0,6,0,0">
                <TextBlock Text="Ignore outlines under (m²)" Style="{StaticResource Lbl}"/>
                <TextBox x:Name="txtMinArea" ToolTip="Small closed outlines (a kiosk, a closed-in wall stub) are not treated as buildings."/>
              </DockPanel>
              <TextBlock x:Name="txtBuildingsHint" Foreground="#A8A8A8" TextWrapping="Wrap" Margin="0,4,0,4"
                         Text="Shared by every grid and exterior option: they stack together around each building."/>
              <DockPanel x:Name="rowType" Margin="0,6,0,0">
                <TextBlock Text="Dimension type" Style="{StaticResource Lbl}"/>
                <ComboBox x:Name="cmbType"/>
              </DockPanel>
              <DockPanel x:Name="rowWall" Margin="0,6,0,0">
                <TextBlock Text="Wall reference" Style="{StaticResource Lbl}"/>
                <ComboBox x:Name="cmbWall"/>
              </DockPanel>
              <DockPanel x:Name="rowOpen" Margin="0,6,0,0">
                <TextBlock Text="Opening reference" Style="{StaticResource Lbl}"/>
                <ComboBox x:Name="cmbOpen"/>
              </DockPanel>
              <DockPanel x:Name="rowPlanes" Margin="0,6,0,0">
                <TextBlock Text="Reference plane names" Style="{StaticResource Lbl}"/>
                <TextBox x:Name="txtPlanes" ToolTip="Comma separated. Used first when the family has a reference plane with one of these names."/>
              </DockPanel>
              <DockPanel x:Name="rowTie" Margin="0,6,0,0">
                <TextBlock Text="Tie to" Style="{StaticResource Lbl}"/>
                <ComboBox x:Name="cmbTie"/>
              </DockPanel>
              <DockPanel x:Name="rowOffset" Margin="0,6,0,0">
                <TextBlock Text="Offset on paper (mm)" Style="{StaticResource Lbl}"/>
                <TextBox x:Name="txtOffset"/>
              </DockPanel>
              <DockPanel x:Name="rowSides" Margin="0,6,0,0">
                <TextBlock Text="Sides" Style="{StaticResource Lbl}"/>
                <WrapPanel>
                  <CheckBox x:Name="chkTop" Content="Top"/>
                  <CheckBox x:Name="chkRight" Content="Right"/>
                  <CheckBox x:Name="chkBottom" Content="Bottom"/>
                  <CheckBox x:Name="chkLeft" Content="Left"/>
                </WrapPanel>
              </DockPanel>
              <DockPanel x:Name="rowGridV" Margin="0,6,0,0">
                <TextBlock Text="Up-down grids on" Style="{StaticResource Lbl}"/>
                <ComboBox x:Name="cmbGridV"/>
              </DockPanel>
              <DockPanel x:Name="rowGridH" Margin="0,6,0,0">
                <TextBlock Text="Left-right grids on" Style="{StaticResource Lbl}"/>
                <ComboBox x:Name="cmbGridH"/>
              </DockPanel>
              <DockPanel x:Name="rowLevelSide" Margin="0,6,0,0">
                <TextBlock Text="Level string on" Style="{StaticResource Lbl}"/>
                <ComboBox x:Name="cmbLevelSide"/>
              </DockPanel>
              <WrapPanel x:Name="rowChecks" Margin="0,10,0,0">
                <CheckBox x:Name="chkCollision" Content="Avoid text collisions"/>
                <CheckBox x:Name="chkReuse" Content="Reuse existing dimensions"/>
                <CheckBox x:Name="chkZero" Content="Remove zero segments"/>
              </WrapPanel>
            </StackPanel>

            <StackPanel x:Name="pnlByLine" Visibility="Collapsed">
              <TextBlock Text="By line" FontSize="16" FontWeight="SemiBold"/>
              <TextBlock Foreground="#A8A8A8" TextWrapping="Wrap" Margin="0,4,0,4"
                         Text="After Run, pick two points in the active plan. Everything the line crosses gets one string along it. Keep picking pairs; press Esc to finish."/>
              <DockPanel Margin="0,6,0,0">
                <TextBlock Text="Dimension type" Style="{StaticResource Lbl}"/>
                <ComboBox x:Name="cmbBLType"/>
              </DockPanel>
              <DockPanel Margin="0,6,0,0">
                <TextBlock Text="Wall reference" Style="{StaticResource Lbl}"/>
                <ComboBox x:Name="cmbBLWall"/>
              </DockPanel>
              <WrapPanel Margin="0,10,0,0">
                <CheckBox x:Name="chkBLGrids" Content="Include grids"/>
                <CheckBox x:Name="chkBLFam" Content="Include columns and fixtures"/>
              </WrapPanel>
            </StackPanel>

            <StackPanel x:Name="pnlLayout">
              <DockPanel Margin="0,22,0,0">
                <TextBlock Text="First string offset (mm)" Style="{StaticResource Lbl}"/>
                <TextBox x:Name="txtFirst"/>
              </DockPanel>
              <DockPanel Margin="0,6,0,0">
                <TextBlock Text="Gap between strings (mm)" Style="{StaticResource Lbl}"/>
                <TextBox x:Name="txtGap"/>
              </DockPanel>
              <WrapPanel Margin="0,10,0,0">
                <CheckBox x:Name="chkReview" Content="Review before keeping"/>
                <CheckBox x:Name="chkReplace" Content="Replace the last run in these views"/>
                <CheckBox x:Name="chkMark" Content="Mark doubtful references with red circles"/>
              </WrapPanel>
            </StackPanel>

            <StackPanel x:Name="pnlPreview" Margin="0,16,0,0">
              <Border BorderBrush="#393939" BorderThickness="0,1,0,0" Padding="0,8,0,0">
                <DockPanel>
                  <TextBlock x:Name="txtPreviewNote" DockPanel.Dock="Right" Foreground="#A8A8A8" FontSize="11"/>
                  <TextBlock Text="PREVIEW" Style="{StaticResource Cap}" Margin="0"/>
                </DockPanel>
              </Border>
              <UniformGrid x:Name="grdPreview" Rows="1" Margin="0,6,0,0"/>
              <WrapPanel Margin="0,6,0,0">
                <StackPanel Orientation="Horizontal" Margin="0,0,14,0">
                  <Rectangle Width="14" Height="2" Fill="#42BE65" VerticalAlignment="Center" Margin="0,0,5,0"/>
                  <TextBlock Text="Grids" Foreground="#A8A8A8" FontSize="11"/>
                </StackPanel>
                <StackPanel Orientation="Horizontal" Margin="0,0,14,0">
                  <Rectangle Width="14" Height="2" Fill="#4589FF" VerticalAlignment="Center" Margin="0,0,5,0"/>
                  <TextBlock Text="Exterior" Foreground="#A8A8A8" FontSize="11"/>
                </StackPanel>
                <StackPanel Orientation="Horizontal" Margin="0,0,14,0">
                  <Rectangle Width="14" Height="2" Fill="#FA4D56" VerticalAlignment="Center" Margin="0,0,5,0"/>
                  <TextBlock Text="Interior" Foreground="#A8A8A8" FontSize="11"/>
                </StackPanel>
                <StackPanel Orientation="Horizontal" Margin="0,0,14,0">
                  <Rectangle Width="14" Height="2" Fill="#F1C21B" VerticalAlignment="Center" Margin="0,0,5,0"/>
                  <TextBlock Text="Elevations and sections" Foreground="#A8A8A8" FontSize="11"/>
                </StackPanel>
              </WrapPanel>
            </StackPanel>
          </StackPanel>
        </ScrollViewer>
      </Border>
    </Grid>

    <DockPanel Grid.Row="2" Margin="0,12,0,0">
      <StackPanel DockPanel.Dock="Right" Orientation="Horizontal">
        <Button x:Name="btnCancel" Style="{StaticResource Btn}" Content="Cancel"/>
        <Button x:Name="btnRun" Style="{StaticResource Primary}" Content="Run"/>
      </StackPanel>
      <StackPanel Orientation="Horizontal">
        <TextBlock Text="Preset" Foreground="#A8A8A8" VerticalAlignment="Center" Margin="0,0,8,0"/>
        <ComboBox x:Name="cmbPreset" Width="260"/>
        <TextBox x:Name="txtPresetName" Width="170" Margin="12,0,0,0" ToolTip="Name for Save preset"/>
        <Button x:Name="btnSavePreset" Style="{StaticResource Btn}" Content="Save preset"/>
        <Button x:Name="btnDeletePreset" Style="{StaticResource Btn}" Content="Delete preset"/>
      </StackPanel>
    </DockPanel>
  </Grid>
</Window>
"""

_BC = BrushConverter()


def brush(hexstr):
    return _BC.ConvertFromString(hexstr)


def _num(text, fallback):
    try:
        return float(str(text).replace(",", "."))
    except Exception:
        return fallback


class AutoDimWindow(object):
    """data: dict(dim_types=[names], views=[(label, id, kind)],
    sheets=[(label, id)], active_kind=str)"""

    def __init__(self, state, presets, data, owner_handle=None):
        self.state = copy.deepcopy(state)
        self.presets = presets
        self.data = data
        self.result = False
        self.current = None
        self._loading = [False]
        self.w = XamlReader.Parse(XAML)
        if owner_handle is not None:
            try:
                from System.Windows.Interop import WindowInteropHelper
                WindowInteropHelper(self.w).Owner = owner_handle
            except Exception:
                pass
        f = self.w.FindName
        for n in ("tglByView", "tglByLine", "tglActive", "tglViews", "tglSheets",
                  "txtViewSearch", "txtViewCount", "lstViews", "pnlOptions",
                  "txtOptSearch", "btnCheckAll", "btnUncheckAll", "lstOptions",
                  "pnlOption", "txtOptTitle", "txtOptTip", "rowType", "cmbType",
                  "rowWall", "cmbWall", "rowOpen", "cmbOpen", "rowPlanes", "txtPlanes",
                  "rowTie", "cmbTie", "rowOffset", "txtOffset", "rowSides",
                  "chkTop", "chkRight", "chkBottom", "chkLeft", "rowGridV", "cmbGridV",
                  "rowGridH", "cmbGridH", "rowLevelSide", "cmbLevelSide", "rowChecks",
                  "chkCollision", "chkReuse", "chkZero", "rowBuildings", "tglOneBuilding",
                  "tglSepBuildings", "rowMerge", "txtMerge", "rowMinArea", "txtMinArea",
                  "txtBuildingsHint", "pnlByLine", "cmbBLType",
                  "cmbBLWall", "chkBLGrids", "chkBLFam", "pnlLayout", "txtFirst", "txtGap", "chkReview", "chkReplace",
                  "chkMark", "pnlPreview", "txtPreviewNote", "grdPreview", "btnCancel", "btnRun", "cmbPreset", "txtPresetName",
                  "btnSavePreset", "btnDeletePreset"):
            setattr(self, n, f(n))
        self._fill_static()
        self._build_options()
        self._load_global()
        self._wire()
        self._select_first_option()
        self._filter_options()
        self._refresh_preview()

    # ------------------------------------------------------------ build
    def _fill_static(self):
        types = [u"<Default>"] + list(self.data.get("dim_types", []))
        for cmb in (self.cmbType, self.cmbBLType):
            for t in types:
                cmb.Items.Add(t)
        for cmb, vals in ((self.cmbWall, gs.WALL_REFS[:4]), (self.cmbOpen, gs.OPEN_REFS),
                          (self.cmbGridV, gs.GRID_V_SIDES), (self.cmbGridH, gs.GRID_H_SIDES),
                          (self.cmbLevelSide, gs.LEVEL_SIDES), (self.cmbBLWall, gs.WALL_REFS)):
            for v in vals:
                cmb.Items.Add(v)
        self._fill_presets()

    def _fill_presets(self, select=None):
        self._loading[0] = True
        self.cmbPreset.Items.Clear()
        self.cmbPreset.Items.Add(u"(current settings)")
        for n in sorted(self.presets.keys()):
            self.cmbPreset.Items.Add(n)
        for n in gs.BUILTIN_NAMES:
            self.cmbPreset.Items.Add(u"Built-in: " + n)
        self.cmbPreset.SelectedIndex = 0
        if select is not None:
            for i in range(self.cmbPreset.Items.Count):
                if self.cmbPreset.Items[i] == select:
                    self.cmbPreset.SelectedIndex = i
        self._loading[0] = False

    def _build_options(self):
        self.option_items = []
        self.header_items = []
        self.lstOptions.Items.Clear()
        group = None
        for o in gs.OPTIONS:
            if o.group != group:
                group = o.group
                hdr = ListBoxItem()
                tb = TextBlock()
                tb.Text = group.upper()
                tb.FontWeight = FontWeights.SemiBold
                tb.FontSize = 11
                tb.Foreground = brush("#F1C21B")
                tb.Margin = Thickness(0, 8, 0, 2)
                hdr.Content = tb
                hdr.IsHitTestVisible = False
                hdr.Focusable = False
                hdr.Tag = "hdr:" + group
                self.lstOptions.Items.Add(hdr)
                self.header_items.append((group, hdr))
            item = ListBoxItem()
            cb = CheckBox()
            cb.Content = o.label
            cb.Margin = Thickness(0)
            cb.IsChecked = bool(self.state["options"][o.key].get("enabled"))
            cb.Tag = o.key
            cb.Checked += RoutedEventHandler(self._on_opt_check)
            cb.Unchecked += RoutedEventHandler(self._on_opt_check)
            item.Content = cb
            item.Tag = o.key
            self.lstOptions.Items.Add(item)
            self.option_items.append((o, item, cb))

    def _build_views(self):
        self.view_items = []
        self.lstViews.Items.Clear()
        scope = self.state["global"].get("scope", "active")
        src = self.data.get("sheets", []) if scope == "sheets" else self.data.get("views", [])
        if scope == "active":
            src = []
        self._shown_scope = scope
        checked = set(self.state["global"].get("picked_" + scope, []) or [])
        for entry in src:
            label, vid = entry[0], entry[1]
            item = ListBoxItem()
            cb = CheckBox()
            cb.Content = label
            cb.Margin = Thickness(0)
            cb.Tag = vid
            cb.IsChecked = vid in checked
            cb.Checked += RoutedEventHandler(self._on_view_check)
            cb.Unchecked += RoutedEventHandler(self._on_view_check)
            item.Content = cb
            self.lstViews.Items.Add(item)
            self.view_items.append((label, item, cb))
        self.lstViews.IsEnabled = scope != "active"
        self.txtViewSearch.IsEnabled = scope != "active"
        self._filter_views()
        self._update_count()

    # ------------------------------------------------------------ events
    def _wire(self):
        rh = RoutedEventHandler
        self.tglByView.Click += rh(lambda s, e: self._set_mode("view"))
        self.tglByLine.Click += rh(lambda s, e: self._set_mode("line"))
        self.tglActive.Click += rh(lambda s, e: self._set_scope("active"))
        self.tglViews.Click += rh(lambda s, e: self._set_scope("views"))
        self.tglSheets.Click += rh(lambda s, e: self._set_scope("sheets"))
        self.tglOneBuilding.Click += rh(lambda s, e: self._set_buildings("One building"))
        self.tglSepBuildings.Click += rh(lambda s, e: self._set_buildings("Separate buildings"))
        self.txtViewSearch.TextChanged += lambda s, e: self._filter_views()
        self.txtOptSearch.TextChanged += lambda s, e: self._filter_options()
        self.lstOptions.SelectionChanged += lambda s, e: self._on_opt_select()
        self.btnCheckAll.Click += rh(lambda s, e: self._check_all(True))
        self.btnUncheckAll.Click += rh(lambda s, e: self._check_all(False))
        self.btnCancel.Click += rh(lambda s, e: self.w.Close())
        self.btnRun.Click += rh(self._on_run)
        self.btnSavePreset.Click += rh(self._on_save_preset)
        self.btnDeletePreset.Click += rh(self._on_delete_preset)
        self.cmbPreset.SelectionChanged += lambda s, e: self._on_preset()

    def _set_mode(self, mode):
        self.state["global"]["mode"] = mode
        self.tglByView.IsChecked = mode == "view"
        self.tglByLine.IsChecked = mode == "line"
        line = mode == "line"
        self.pnlOptions.IsEnabled = not line
        self.pnlOption.Visibility = Visibility.Collapsed if line else Visibility.Visible
        self.pnlByLine.Visibility = Visibility.Visible if line else Visibility.Collapsed
        for t in (self.tglViews, self.tglSheets):
            t.IsEnabled = not line
        if line:
            self._set_scope("active")
        self._refresh_preview()

    def _set_scope(self, scope):
        self._store_picked()
        self.state["global"]["scope"] = scope
        self.tglActive.IsChecked = scope == "active"
        self.tglViews.IsChecked = scope == "views"
        self.tglSheets.IsChecked = scope == "sheets"
        self._build_views()
        self._filter_options()
        self._refresh_preview()

    def _store_picked(self):
        scope = getattr(self, "_shown_scope", None)
        if scope in (None, "active") or not hasattr(self, "view_items"):
            return
        self.state["global"]["picked_" + scope] = [cb.Tag for _l, _i, cb in self.view_items
                                                   if cb.IsChecked]

    def _on_view_check(self, sender, e):
        self._update_count()
        self._refresh_preview()

    def _update_count(self):
        scope = self.state["global"].get("scope", "active")
        if scope == "active":
            self.txtViewCount.Text = u"Runs in the view that is open now."
            return
        n = sum(1 for _l, _i, cb in self.view_items if cb.IsChecked)
        what = "sheets" if scope == "sheets" else "views"
        self.txtViewCount.Text = u"{0} {1} checked".format(n, what)

    def _filter_views(self):
        q = (self.txtViewSearch.Text or "").lower().strip()
        for label, item, _cb in getattr(self, "view_items", []):
            item.Visibility = Visibility.Visible if (not q or q in label.lower()) else Visibility.Collapsed

    def _group_visible(self, group):
        """Elevations and sections only make sense when an elevation or
        section is the active view, or when views or sheets are picked."""
        if group != gs.G_ELV:
            return True
        if self.state["global"].get("scope", "active") != "active":
            return True
        return self.data.get("active_pkind") in ("elev", "sect")

    def _filter_options(self):
        q = (self.txtOptSearch.Text or "").lower().strip()
        for group, hdr in getattr(self, "header_items", []):
            hdr.Visibility = Visibility.Visible if self._group_visible(group) else Visibility.Collapsed
        for o, item, _cb in getattr(self, "option_items", []):
            hit = (not q or q in o.label.lower() or q in o.group.lower()) and \
                self._group_visible(o.group)
            item.Visibility = Visibility.Visible if hit else Visibility.Collapsed

    def _check_all(self, on):
        for o, item, cb in self.option_items:
            if not on or item.Visibility == Visibility.Visible:
                cb.IsChecked = on

    def _on_opt_check(self, sender, e):
        key = sender.Tag
        self.state["options"][key]["enabled"] = bool(sender.IsChecked)
        self._refresh_preview()

    # ------------------------------------------------------------ preview
    def _preview_kinds(self):
        """View types the run will touch: 'plan', 'elev', 'sect'."""
        g = self.state["global"]
        scope = g.get("scope", "active")
        found = set()
        if scope == "active":
            k = self.data.get("active_pkind")
            if k:
                found.add(k)
        else:
            checked = set(cb.Tag for _l, _i, cb in getattr(self, "view_items", [])
                          if cb.IsChecked)
            if scope == "views":
                for entry in self.data.get("views", []):
                    if entry[1] in checked and len(entry) > 3 and entry[3]:
                        found.add(entry[3])
            else:
                for entry in self.data.get("sheets", []):
                    if entry[1] in checked and len(entry) > 2:
                        found.update(k for k in entry[2] if k)
        return [k for k in ("plan", "elev", "sect") if k in found]

    def _preview_message(self, text):
        b = Border()
        b.Background = brush("#1E1E1E")
        b.CornerRadius = CornerRadius(4)
        b.Padding = Thickness(12)
        tb = TextBlock()
        tb.Text = text
        tb.Foreground = brush("#A8A8A8")
        tb.FontSize = 11
        tb.TextWrapping = TextWrapping.Wrap
        tb.HorizontalAlignment = HorizontalAlignment.Center
        b.Child = tb
        return b

    def _refresh_preview(self):
        grid = getattr(self, "grdPreview", None)
        if grid is None or not hasattr(self, "option_items"):
            return
        grid.Children.Clear()
        g = self.state["global"]
        if g.get("mode") == "line":
            grid.Columns = 1
            grid.Children.Add(self._preview_message(
                u"By line: pick two points in the plan after Run."))
            self.txtPreviewNote.Text = u""
            return
        kinds = self._preview_kinds()
        if not kinds:
            grid.Columns = 1
            msg = (u"Open a plan, elevation or section to see a preview."
                   if g.get("scope", "active") == "active"
                   else u"Check views or sheets to see a preview.")
            grid.Children.Add(self._preview_message(msg))
            self.txtPreviewNote.Text = u""
            return
        on = set(k for k, s in self.state["options"].items() if s.get("enabled"))
        separate = g.get("buildings_mode") == "Separate buildings"
        names = {"plan": u"Plan", "elev": u"Elevation", "sect": u"Section"}
        grid.Columns = len(kinds)
        for k in kinds:
            pane = Border()
            pane.Background = brush("#1E1E1E")
            pane.CornerRadius = CornerRadius(4)
            pane.Padding = Thickness(4)
            pane.Margin = Thickness(2, 0, 2, 0)
            sp = StackPanel()
            lbl = TextBlock()
            lbl.Text = names[k]
            lbl.Foreground = brush("#A8A8A8")
            lbl.FontSize = 11
            sp.Children.Add(lbl)
            try:
                vb = gp.to_wpf(gp.build(k, on, separate))
                vb.MaxHeight = 230
                sp.Children.Add(vb)
            except Exception as ex:
                err = TextBlock()
                err.Text = u"Preview failed: {0}".format(ex)
                err.Foreground = brush("#FA4D56")
                err.TextWrapping = TextWrapping.Wrap
                sp.Children.Add(err)
            pane.Child = sp
            grid.Children.Add(pane)
        if g.get("scope", "active") == "active":
            self.txtPreviewNote.Text = u"Active view"
        else:
            self.txtPreviewNote.Text = u"{0} view type{1}".format(
                len(kinds), "" if len(kinds) == 1 else "s")

    def _select_first_option(self):
        for o, item, _cb in self.option_items:
            self.lstOptions.SelectedItem = item
            break

    def _on_opt_select(self):
        item = self.lstOptions.SelectedItem
        if item is None or not isinstance(item.Tag, str) or item.Tag.startswith("hdr:"):
            return
        self._commit_option()
        self.current = item.Tag
        self._load_option(self.current)

    # ------------------------------------------------------------ option panel
    def _show(self, row, on):
        row.Visibility = Visibility.Visible if on else Visibility.Collapsed

    def _select(self, cmb, value, default_index=0):
        for i in range(cmb.Items.Count):
            if cmb.Items[i] == value:
                cmb.SelectedIndex = i
                return
        cmb.SelectedIndex = default_index

    def _load_option(self, key):
        o = gs.OPTION_BY_KEY[key]
        s = self.state["options"][key]
        f = o.fields
        self.txtOptTitle.Text = u"Dimension Settings"
        views = []
        if "plan" in o.views:
            views.append("floor plans")
        if "ceiling" in o.views:
            views.append("ceiling plans")
        if "elev" in o.views:
            views.append("elevations and sections")
        self.txtOptTip.Text = (o.tip + u"  " if o.tip else u"") + u"Works in " + u", ".join(views) + u"."
        self._load_buildings(gs.F_BUILDINGS in f)
        self._show(self.rowType, gs.F_TYPE in f)
        self._select(self.cmbType, s.get("dimtype") or u"<Default>")
        self._show(self.rowWall, gs.F_WALL in f)
        self._select(self.cmbWall, s.get("wallref"))
        self._show(self.rowOpen, gs.F_OPEN in f)
        self._select(self.cmbOpen, s.get("openref"))
        self._show(self.rowPlanes, gs.F_PLANES in f)
        self.txtPlanes.Text = s.get("refplanes", "")
        self._show(self.rowTie, gs.F_TIE in f)
        self.cmbTie.Items.Clear()
        for v in o.ties:
            self.cmbTie.Items.Add(v)
        self._select(self.cmbTie, s.get("tie"))
        self._show(self.rowOffset, gs.F_OFFSET in f)
        self.txtOffset.Text = str(s.get("offset_mm"))
        self._show(self.rowSides, gs.F_SIDES in f)
        sides = s.get("sides") or []
        self.chkTop.IsChecked = "Top" in sides
        self.chkRight.IsChecked = "Right" in sides
        self.chkBottom.IsChecked = "Bottom" in sides
        self.chkLeft.IsChecked = "Left" in sides
        self._show(self.rowGridV, gs.F_GRIDSIDES in f)
        self._show(self.rowGridH, gs.F_GRIDSIDES in f)
        self._select(self.cmbGridV, s.get("grid_v"))
        self._select(self.cmbGridH, s.get("grid_h"))
        self._show(self.rowLevelSide, gs.F_LEVELSIDE in f)
        self._select(self.cmbLevelSide, s.get("level_side"))
        self.chkCollision.IsChecked = bool(s.get("collision"))
        self.chkReuse.IsChecked = bool(s.get("reuse"))
        self.chkZero.IsChecked = bool(s.get("zero"))

    def _load_buildings(self, on):
        g = self.state["global"]
        mode = g.get("buildings_mode", "One building")
        sep = mode == "Separate buildings"
        self.tglOneBuilding.IsChecked = not sep
        self.tglSepBuildings.IsChecked = sep
        self.txtMerge.Text = str(g.get("building_merge_m"))
        self.txtMinArea.Text = str(g.get("building_min_area_m2"))
        self._show(self.rowBuildings, on)
        self._show(self.txtBuildingsHint, on)
        self._show(self.rowMerge, on and sep)
        self._show(self.rowMinArea, on and sep)

    def _set_buildings(self, mode):
        self.state["global"]["buildings_mode"] = mode
        self._load_buildings(True)
        self._refresh_preview()

    def _commit_option(self):
        key = self.current
        if key is None:
            return
        s = self.state["options"][key]
        t = self.cmbType.SelectedItem
        s["dimtype"] = "" if (t is None or t == u"<Default>") else t
        for k, cmb in (("wallref", self.cmbWall), ("openref", self.cmbOpen),
                       ("tie", self.cmbTie),
                       ("grid_v", self.cmbGridV), ("grid_h", self.cmbGridH),
                       ("level_side", self.cmbLevelSide)):
            if cmb.SelectedItem is not None:
                s[k] = cmb.SelectedItem
        s["refplanes"] = self.txtPlanes.Text or ""
        s["offset_mm"] = _num(self.txtOffset.Text, s.get("offset_mm"))
        sides = []
        for name, chk in (("Top", self.chkTop), ("Right", self.chkRight),
                          ("Bottom", self.chkBottom), ("Left", self.chkLeft)):
            if chk.IsChecked:
                sides.append(name)
        if gs.F_SIDES in gs.OPTION_BY_KEY[key].fields:
            s["sides"] = sides
        if gs.F_BUILDINGS in gs.OPTION_BY_KEY[key].fields:
            g = self.state["global"]
            g["building_merge_m"] = _num(self.txtMerge.Text, g.get("building_merge_m"))
            g["building_min_area_m2"] = _num(self.txtMinArea.Text, g.get("building_min_area_m2"))
        s["collision"] = bool(self.chkCollision.IsChecked)
        s["reuse"] = bool(self.chkReuse.IsChecked)
        s["zero"] = bool(self.chkZero.IsChecked)

    # ------------------------------------------------------------ global
    def _load_global(self):
        g = self.state["global"]
        self.txtFirst.Text = str(g.get("first_offset_mm"))
        self.txtGap.Text = str(g.get("layer_gap_mm"))
        self.chkReview.IsChecked = bool(g.get("review"))
        self.chkReplace.IsChecked = bool(g.get("replace_last"))
        self.chkMark.IsChecked = bool(g.get("mark_doubtful"))
        self._select(self.cmbBLType, g.get("byline_dimtype") or u"<Default>")
        self._select(self.cmbBLWall, g.get("byline_wallref"))
        self.chkBLGrids.IsChecked = bool(g.get("byline_grids"))
        self.chkBLFam.IsChecked = bool(g.get("byline_families"))
        scope = g.get("scope", "active")
        if scope == "active" and self.data.get("active_kind") is None:
            scope = "views"
        self._set_scope(scope)
        self._set_mode(g.get("mode", "view"))

    def _commit_global(self):
        g = self.state["global"]
        g["first_offset_mm"] = _num(self.txtFirst.Text, g.get("first_offset_mm"))
        g["layer_gap_mm"] = _num(self.txtGap.Text, g.get("layer_gap_mm"))
        g["review"] = bool(self.chkReview.IsChecked)
        g["replace_last"] = bool(self.chkReplace.IsChecked)
        g["mark_doubtful"] = bool(self.chkMark.IsChecked)
        t = self.cmbBLType.SelectedItem
        g["byline_dimtype"] = "" if (t is None or t == u"<Default>") else t
        if self.cmbBLWall.SelectedItem is not None:
            g["byline_wallref"] = self.cmbBLWall.SelectedItem
        g["byline_grids"] = bool(self.chkBLGrids.IsChecked)
        g["byline_families"] = bool(self.chkBLFam.IsChecked)
        self._store_picked()

    def commit(self):
        self._commit_option()
        self._commit_global()

    # ------------------------------------------------------------ presets
    def _apply_state(self, st):
        self.state = gs.normalise(copy.deepcopy(st))
        for o, item, cb in self.option_items:
            cb.IsChecked = bool(self.state["options"][o.key].get("enabled"))
        self._load_global()
        if self.current:
            self._load_option(self.current)

    def _on_preset(self):
        if self._loading[0]:
            return
        sel = self.cmbPreset.SelectedItem
        if sel is None or sel == u"(current settings)":
            return
        if sel.startswith(u"Built-in: "):
            st = gs.builtin_preset(sel[len(u"Built-in: "):])
            # keep the scope the user already picked
            keep = dict((k, self.state["global"].get(k)) for k in
                        ("scope", "picked_views", "picked_sheets", "mode"))
            st["global"].update(dict((k, v) for k, v in keep.items() if v is not None))
        else:
            st = self.presets.get(sel)
        if st:
            self._shown_scope = None
            self._apply_state(st)
            self.txtPresetName.Text = "" if sel.startswith(u"Built-in: ") else sel

    def _on_save_preset(self, sender, e):
        name = (self.txtPresetName.Text or "").strip()
        if not name or name.startswith(u"Built-in") or name == u"(current settings)":
            self.txtPresetName.Focus()
            return
        self.commit()
        self.presets[name] = copy.deepcopy(self.state)
        gs.save(self.state, self.presets)
        self._fill_presets(select=name)

    def _on_delete_preset(self, sender, e):
        sel = self.cmbPreset.SelectedItem
        if sel and sel in self.presets:
            del self.presets[sel]
            gs.save(self.state, self.presets)
            self._fill_presets()

    # ------------------------------------------------------------ run
    def _on_run(self, sender, e):
        self.commit()
        g = self.state["global"]
        if g.get("mode") == "view":
            if not any(self.state["options"][o.key].get("enabled") for o in gs.OPTIONS):
                self.txtOptTip.Text = u"Check at least one dimension option before Run."
                return
            scope = g.get("scope")
            if scope != "active" and not g.get("picked_" + scope):
                self.txtViewCount.Text = u"Check at least one item in the list."
                return
        self.result = True
        self.w.Close()

    def show(self):
        frame = DispatcherFrame()

        def closed(s, e):
            frame.Continue = False
        self.w.Closed += EventHandler(closed)
        self.w.Show()
        Dispatcher.PushFrame(frame)
        return self.result
