"""Small cross-platform helpers shared by the desktop UI.

The original desktop build targeted Windows.  Keeping the few operating
system differences here avoids scattering ``sys.platform`` checks through the
large GUI modules and, importantly, gives macOS the same open/reveal/trash
behaviour users expect from Finder.
"""
import os
import shutil
import subprocess
import sys
import time
import uuid

IS_WINDOWS = sys.platform == 'win32'
IS_MACOS = sys.platform == 'darwin'


def exe_name(name):
    """Executable file name for *name* on this platform."""
    return name + '.exe' if IS_WINDOWS else name


def data_base():
    """Base directory below which the VideoDownloader data folder lives."""
    if IS_WINDOWS:
        return os.environ.get('APPDATA') or os.path.expanduser('~')
    if IS_MACOS:
        return os.path.expanduser('~/Library/Application Support')
    return os.environ.get('XDG_DATA_HOME') or os.path.expanduser('~/.local/share')


def _detached_popen(args):
    """Start a user-facing helper that must outlive this application."""
    kwargs = {'stdin': subprocess.DEVNULL, 'stdout': subprocess.DEVNULL,
              'stderr': subprocess.DEVNULL, 'close_fds': True}
    if not IS_WINDOWS:
        kwargs['start_new_session'] = True
    try:
        from . import proc_job
        with proc_job.detached():
            return subprocess.Popen(args, **kwargs)
    except Exception:
        return subprocess.Popen(args, **kwargs)


def open_path(path):
    """Open a file, folder or URL with the operating system's default app."""
    target = str(path)
    if IS_WINDOWS:
        os.startfile(target)  # noqa: S606 - intentional shell open on Windows
        return
    opener = 'open' if IS_MACOS else 'xdg-open'
    _detached_popen([opener, target])


def reveal_path(path):
    """Show *path* selected in Finder/Explorer (or open its parent elsewhere)."""
    target = os.path.abspath(str(path))
    if IS_WINDOWS:
        if os.path.exists(target):
            _detached_popen(['explorer', '/select,', os.path.normpath(target)])
        elif os.path.isdir(os.path.dirname(target)):
            open_path(os.path.dirname(target))
        return
    if IS_MACOS and os.path.exists(target):
        _detached_popen(['open', '-R', target])
    elif os.path.isdir(os.path.dirname(target)):
        open_path(os.path.dirname(target))


def trash_path(path):
    """Move *path* to the user's Trash/Recycle Bin.  Return True on success."""
    target = os.path.abspath(str(path))
    if not os.path.exists(target):
        return False
    if IS_MACOS:
        trash = os.path.expanduser('~/.Trash')
        try:
            os.makedirs(trash, exist_ok=True)
            dest = os.path.join(trash, os.path.basename(target.rstrip(os.sep)) or 'untitled')
            if os.path.exists(dest):
                stem, ext = os.path.splitext(dest)
                dest = f'{stem} {time.strftime("%Y-%m-%d %H.%M.%S")}-{uuid.uuid4().hex[:6]}{ext}'
            shutil.move(target, dest)
            return not os.path.exists(target)
        except OSError:
            return False
    if not IS_WINDOWS:
        gio = shutil.which('gio')
        if gio:
            try:
                return subprocess.run([gio, 'trash', target], capture_output=True,
                                      timeout=20).returncode == 0
            except (OSError, subprocess.SubprocessError):
                return False
    return False


def install_startfile_shim():
    """Provide os.startfile on POSIX for the legacy GUI call sites.

    Windows already has it.  On macOS/Linux the shim delegates to open_path;
    the optional Windows verb/arguments are ignored because the only caller
    that passes them is the Windows installer path.
    """
    if not hasattr(os, 'startfile'):
        os.startfile = lambda path, *args, **kwargs: open_path(path)  # type: ignore[attr-defined]


def current_platform_key():
    if IS_WINDOWS:
        return 'windows'
    if IS_MACOS:
        return 'macos'
    return 'linux'
