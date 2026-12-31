"""Enable Explorer drops on our Tk window without a global input hook."""
import ctypes as ct
from ctypes import wintypes as wt


def enable(root, on_drop):
    shell = ct.WinDLL('shell32')
    cc = ct.WinDLL('comctl32')
    element = ct.c_size_t
    result = ct.c_ssize_t
    base_args = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    callback = ct.WINFUNCTYPE(result, *base_args, element, element)
    cc.SetWindowSubclass.argtypes = [wt.HWND, callback, element, element]
    cc.RemoveWindowSubclass.argtypes = [wt.HWND, callback, element]
    cc.DefSubclassProc.argtypes = base_args
    cc.DefSubclassProc.restype = result
    shell.DragAcceptFiles.argtypes = [wt.HWND, wt.BOOL]
    shell.DragAcceptFiles.restype = None
    shell.DragFinish.argtypes = [wt.HANDLE]
    shell.DragFinish.restype = None
    shell.DragQueryFileW.argtypes = [wt.HANDLE, wt.UINT, wt.LPWSTR, wt.UINT]
    shell.DragQueryFileW.restype = wt.UINT
    root.update_idletasks()
    hwnd = int(str(root.tk.call('wm', 'frame', root._w)), 0)

    # Avoid a ctypes callback cycle retaining the Tcl interpreter after shutdown.
    @callback
    def handler(window, message, wparam, lparam, uid, ref):
        if message != 0x0233:  # WM_DROPFILES
            return cc.DefSubclassProc(window, message, wparam, lparam)
        paths = []
        try:
            count = shell.DragQueryFileW(wparam, 0xffffffff, None, 0)
            for i in range(count):
                length = shell.DragQueryFileW(wparam, i, None, 0)
                buf = ct.create_unicode_buffer(length + 1)
                if shell.DragQueryFileW(wparam, i, buf, length+1):
                    paths.append(buf.value)
        finally:
            shell.DragFinish(wparam)
        root.after_idle(on_drop, paths)
        return 0

    if not cc.SetWindowSubclass(hwnd, handler, 1, 0):
        raise OSError('无法注册文件拖放')
    shell.DragAcceptFiles(hwnd, True)

    def disable():
        nonlocal root, on_drop
        shell.DragAcceptFiles(hwnd, False)
        cc.RemoveWindowSubclass(hwnd, handler, 1)
        root = on_drop = None
    return disable
