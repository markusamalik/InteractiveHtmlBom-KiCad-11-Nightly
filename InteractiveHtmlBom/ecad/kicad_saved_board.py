"""Read a saved board when Windows routes KiCad IPC to another instance."""

import ctypes
import subprocess
import tempfile
import time
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path

from kipy import KiCad
from kipy.errors import ApiError, ConnectionError
from kipy.proto.common import ApiStatusCode

from ..errors import ParsingException


_REOPEN = ('KiCad stellt gerade keine eindeutige Verbindung zur Platine her. '
           'Speichere deine Änderungen, schließe alle KiCad-Fenster und '
           'öffne nur das gewünschte Projekt. Klicke dann erneut auf iBom.')
_SAVE = ('Mehrere KiCad-Sitzungen teilen sich denselben Anschluss. '
         'Speichere die Platine mit Strg+S und klicke erneut auf iBom.')


def _process_command_line(pid):
    """Get the executable and arguments of the same-user launching process."""
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    open_process = kernel.OpenProcess
    open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    open_process.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel.LocalFree.restype = wintypes.HLOCAL
    query = ctypes.WinDLL('ntdll').NtQueryInformationProcess
    query.argtypes = [wintypes.HANDLE, wintypes.ULONG, ctypes.c_void_p,
                      wintypes.ULONG, ctypes.POINTER(wintypes.ULONG)]
    query.restype = wintypes.LONG

    class UnicodeString(ctypes.Structure):
        _fields_ = [('length', wintypes.USHORT),
                    ('maximum_length', wintypes.USHORT),
                    ('buffer', ctypes.c_void_p)]

    handle = open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        size = wintypes.ULONG()
        command_line_class = 60  # ProcessCommandLineInformation
        query(handle, command_line_class, None, 0, ctypes.byref(size))
        if size.value < ctypes.sizeof(UnicodeString):
            raise OSError('KiCad did not expose its command line')
        buffer = ctypes.create_string_buffer(size.value)
        if query(handle, command_line_class, buffer, size.value, None) != 0:
            raise OSError('Could not read the KiCad command line')
        value = UnicodeString.from_buffer(buffer)
        command_line = ctypes.wstring_at(value.buffer, value.length // 2)
    finally:
        kernel.CloseHandle(handle)

    split = ctypes.WinDLL('shell32', use_last_error=True).CommandLineToArgvW
    split.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    split.restype = ctypes.POINTER(wintypes.LPWSTR)
    argc = ctypes.c_int()
    argv = split(command_line, ctypes.byref(argc))
    if not argv:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return [argv[index] for index in range(argc.value)]
    finally:
        kernel.LocalFree(argv)


def _find_saved_board(argv, titles):
    """Require one absolute launch path and a matching board editor window."""
    if not argv:
        raise ParsingException(_REOPEN)
    boards = set()
    for argument in argv[1:]:
        path = Path(argument)
        if path.is_absolute() and path.suffix.lower() in ('.kicad_pro', '.kicad_pcb'):
            boards.add(path.with_suffix('.kicad_pcb').resolve())
    if len(boards) != 1:
        raise ParsingException(_REOPEN)
    board_path = boards.pop()
    editor_titles = [
        title.partition(' — ')[0] for title in titles
        if title.endswith((' — Leiterplatteneditor', ' — PCB Editor'))
    ]
    if len(editor_titles) != 1:
        raise ParsingException(_REOPEN)
    title = editor_titles[0]
    if title.lstrip('*').casefold() != board_path.stem.casefold():
        raise ParsingException(_REOPEN)
    if title.startswith('*') or not board_path.is_file():
        raise ParsingException(_SAVE)
    return board_path


@contextmanager
def open_saved_board(owner_pid, get_titles, log):
    try:
        argv = _process_command_line(owner_pid)
        board_path = _find_saved_board(argv, get_titles(owner_pid))
        cli = Path(argv[0]).resolve().with_name('kicad-cli.exe')
        if not cli.is_file():
            raise OSError('kicad-cli.exe is missing from the KiCad installation')
    except OSError as error:
        log('Could not locate the saved board: %s' % error)
        raise ParsingException(_REOPEN) from error

    with tempfile.TemporaryDirectory(prefix='ibom-') as tmp:
        socket_path = str(Path(tmp) / 'api.sock')
        command = [str(cli), 'api-server', '--socket', socket_path, str(board_path)]
        with tempfile.TemporaryFile() as output:
            try:
                server = subprocess.Popen(
                    command, stdout=output, stderr=output,
                    creationflags=subprocess.CREATE_NO_WINDOW)
            except OSError as error:
                log('Could not start the private KiCad API: %s' % error)
                raise ParsingException(_REOPEN) from error
            try:
                # The empty token applies only to our private server.
                kicad = KiCad(socket_path='ipc://' + socket_path, kicad_token='')
                deadline = time.monotonic() + 8
                while server.poll() is None and time.monotonic() < deadline:
                    try:
                        board = kicad.get_board()
                    except ConnectionError:
                        pass
                    except ApiError as error:
                        if error.code != ApiStatusCode.AS_NOT_READY:
                            raise
                    else:
                        break
                    time.sleep(0.15)
                else:
                    raise ParsingException(_REOPEN)

                loaded_path = Path(board.get_project().path) / board.name
                if loaded_path.resolve() != board_path:
                    raise ParsingException(_REOPEN)
                if _find_saved_board(argv, get_titles(owner_pid)) != board_path:
                    raise ParsingException(_REOPEN)
                log('Using private KiCad API for saved board %r' % str(board_path))
                yield kicad, board, str(board_path)
            finally:
                if server.poll() is None:
                    server.terminate()
                server.wait(timeout=5)
                output.seek(0)
                details = output.read(4096).decode('utf-8', errors='replace').strip()
                if details:
                    log('Private KiCad API: %s' % details)
