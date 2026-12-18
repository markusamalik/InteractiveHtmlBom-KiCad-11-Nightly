#!/usr/bin/env python3
"""Entry point for KiCad's IPC plugin system.

KiCad launches this script in its own process (inside the plugin's
virtual environment) when the user clicks the iBOM action button.
Connection parameters are passed via the KICAD_API_SOCKET and
KICAD_API_TOKEN environment variables, which kipy picks up
automatically.

With wxPython available the regular settings dialog is shown;
otherwise the BOM is generated headlessly with the saved
(or default) settings.
"""

import argparse
import os
import sys
import traceback
from contextlib import contextmanager
from datetime import datetime


def _log_path():
    local_app_data = os.environ.get('LOCALAPPDATA')
    if local_app_data:
        log_dir = os.path.join(local_app_data, 'KiCad', '10.99')
    else:
        log_dir = os.path.dirname(os.path.abspath(__file__))
    os.makedirs(log_dir, exist_ok=True)
    return os.path.join(log_dir, 'interactive-html-bom.log')


def _write_log(message):
    try:
        with open(_log_path(), 'a', encoding='utf-8') as log_file:
            log_file.write('%s %s\n' %
                           (datetime.now().isoformat(timespec='seconds'),
                            message))
    except Exception:
        # Logging must never hide the original plugin error.
        pass


def _unhandled_exception(exc_type, exc_value, exc_traceback):
    _write_log('Unhandled exception:\n' + ''.join(
        traceback.format_exception(exc_type, exc_value, exc_traceback)))
    sys.__excepthook__(exc_type, exc_value, exc_traceback)


sys.excepthook = _unhandled_exception

# Prevent InteractiveHtmlBom/__init__.py from trying to register the
# legacy SWIG action plugin when the package is imported.
os.environ['INTERACTIVE_HTML_BOM_CLI_MODE'] = '1'

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from InteractiveHtmlBom.core import ibom  # noqa: E402
from InteractiveHtmlBom.core.config import Config  # noqa: E402
from InteractiveHtmlBom.ecad import get_kicad_ipc_parser  # noqa: E402
from InteractiveHtmlBom.errors import ParsingException  # noqa: E402
from InteractiveHtmlBom.version import version  # noqa: E402
from InteractiveHtmlBom.compat import get_wx, should_create_wx_app  # noqa: E402


def _windows_process_chain():
    """Return ``[(pid, exe_name), ...]`` for this process' ancestors."""
    if os.name != 'nt':
        return []

    import ctypes
    from ctypes import wintypes

    class ProcessEntry32W(ctypes.Structure):
        _fields_ = [
            ('dwSize', wintypes.DWORD),
            ('cntUsage', wintypes.DWORD),
            ('th32ProcessID', wintypes.DWORD),
            ('th32DefaultHeapID', ctypes.c_size_t),
            ('th32ModuleID', wintypes.DWORD),
            ('cntThreads', wintypes.DWORD),
            ('th32ParentProcessID', wintypes.DWORD),
            ('pcPriClassBase', wintypes.LONG),
            ('dwFlags', wintypes.DWORD),
            ('szExeFile', wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.windll.kernel32
    snapshot_processes = kernel32.CreateToolhelp32Snapshot
    snapshot_processes.argtypes = [wintypes.DWORD, wintypes.DWORD]
    snapshot_processes.restype = wintypes.HANDLE
    for function in (kernel32.Process32FirstW, kernel32.Process32NextW):
        function.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry32W)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = snapshot_processes(0x00000002, 0)
    if snapshot == ctypes.c_void_p(-1).value:
        return []

    processes = {}
    try:
        entry = ProcessEntry32W()
        entry.dwSize = ctypes.sizeof(ProcessEntry32W)
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            processes[int(entry.th32ProcessID)] = (
                int(entry.th32ParentProcessID), entry.szExeFile)
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)

    chain = []
    process_id = os.getpid()
    for _ in range(12):
        process = processes.get(process_id)
        if process is None:
            break
        parent_id, _ = process
        parent = processes.get(parent_id)
        if parent_id == 0 or parent_id == process_id or parent is None:
            break
        chain.append((parent_id, parent[1]))
        process_id = parent_id
    return chain


def _windows_window_titles(process_id):
    """Return visible top-level window titles owned by ``process_id``."""
    if os.name != 'nt':
        return []

    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [
        wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]

    titles = []
    enum_proc_type = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    @enum_proc_type
    def enum_proc(hwnd, _):
        owner_id = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner_id))
        if owner_id.value == process_id and user32.IsWindowVisible(hwnd):
            length = user32.GetWindowTextLengthW(hwnd)
            if length:
                buffer = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buffer, length + 1)
                if buffer.value:
                    titles.append(buffer.value)
        return True

    user32.EnumWindows(enum_proc, 0)
    return titles


def _connect_to_board(owner_pid):
    """Keep KiCad's launch token for every connection to the GUI."""
    from kipy import KiCad
    from kipy.errors import ApiError, ConnectionError
    from kipy.proto.common import ApiStatusCode

    if owner_pid is not None and not os.environ.get('KICAD_API_TOKEN'):
        raise _SharedEndpointError('KiCad did not pass its instance token')

    try:
        kicad = KiCad()
        return kicad, kicad.get_board()
    except (ApiError, ConnectionError) as error:
        if (isinstance(error, ApiError) and
                error.code != ApiStatusCode.AS_TOKEN_MISMATCH):
            raise
        socket_path = os.environ.get('KICAD_API_SOCKET', '')
        socket_name = 'api.sock'
        if owner_pid is None or not socket_path.endswith(socket_name):
            raise

        candidate = socket_path[:-len(socket_name)] + 'api-%d.sock' % owner_pid
        try:
            kicad = KiCad(socket_path=candidate, timeout_ms=1000)
            board = kicad.get_board()
        except (ApiError, ConnectionError) as candidate_error:
            _write_log('Per-instance endpoint unavailable: %s' % candidate_error)
        else:
            _write_log('Connected through the per-instance endpoint')
            return kicad, board
        raise _SharedEndpointError(str(error)) from error


class _SharedEndpointError(Exception):
    pass


@contextmanager
def _open_board(owner_pid):
    try:
        kicad, board = _connect_to_board(owner_pid)
    except _SharedEndpointError as error:
        from InteractiveHtmlBom.ecad.kicad_saved_board import open_saved_board

        _write_log('KiCad IPC unavailable: %s' % error)
        with open_saved_board(owner_pid, _windows_window_titles, _write_log) as source:
            yield source
        return

    if not board.name:
        raise ParsingException('Bitte speichere die Platine zuerst in KiCad.')
    yield kicad, board, os.path.join(board.get_project().path, board.name)


def _show_error(message, logger):
    if os.name == 'nt' and logger.cli and getattr(sys, 'stderr', None) is None:
        import ctypes

        ctypes.windll.user32.MessageBoxW(
            None, message, 'Interactive HTML BOM', 0x00010010)
    else:
        logger.error(message)


def main():
    _write_log('Starting Interactive HTML BOM IPC action')
    owner_pid = next((pid for pid, name in _windows_process_chain()
                      if name.lower() in ('kicad.exe', 'pcbnew.exe')), None)
    # Keep the regular dialog for KiCad actions, but allow deterministic
    # headless generation for kicad-cli and automated smoke tests.
    wx = get_wx() if should_create_wx_app() else None
    app = None
    if wx is not None:
        app = wx.App()
        if hasattr(wx, "APP_ASSERT_SUPPRESS"):
            app.SetAssertMode(wx.APP_ASSERT_SUPPRESS)

    logger = ibom.Logger(cli=(wx is None))

    try:
        with _open_board(owner_pid) as (kicad, board, pcb_file_name):
            _write_log('Reading board %r' % pcb_file_name)
            config = Config(version, os.path.dirname(pcb_file_name))
            parser = get_kicad_ipc_parser(
                pcb_file_name, config, logger, kicad, board)

            if wx is not None:
                ibom.run_with_dialog(parser, config, logger)
            else:
                options = argparse.ArgumentParser()
                config.add_options(options, version)
                options.set_defaults(**(config.get_ini_defaults() or {}))
                config.set_from_args(options.parse_args([]))
                ibom.main(parser, config, logger)
    except Exception as error:
        _write_log('Interactive HTML BOM failed:\n' +
                   traceback.format_exc())
        _show_error('%s\n\nProtokoll: %s' % (error, _log_path()), logger)
        return 1

    _write_log('Interactive HTML BOM action finished successfully')
    return 0


if __name__ == '__main__':
    sys.exit(main())
