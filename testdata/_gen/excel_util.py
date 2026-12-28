"""새 Excel 인스턴스만 띄우고, PID 를 기록해 시간 초과 시 그 프로세스만 종료할 수 있게 한다."""
import contextlib, os
import win32com.client, win32process
from common import PARTS


@contextlib.contextmanager
def excel_app():
    xl = win32com.client.DispatchEx("Excel.Application")
    os.makedirs(PARTS, exist_ok=True)
    with open(os.path.join(PARTS, "excel.pid"), "w") as f:
        f.write(str(win32process.GetWindowThreadProcessId(xl.Hwnd)[1]))
    xl.Visible = False
    xl.DisplayAlerts = False
    try:
        yield xl
    finally:
        for wb in list(xl.Workbooks):
            wb.Close(False)
        xl.Quit()
