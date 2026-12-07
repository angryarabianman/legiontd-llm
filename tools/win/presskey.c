/* presskey.exe: послать нажатие клавиши (и клик) окну Warcraft III в том же префиксе Wine.
 * Нужен, чтобы пройти экран "Press any key to continue" после загрузки кастомной карты. */
#include <windows.h>
#include <stdio.h>
static BOOL CALLBACK each(HWND w, LPARAM p) {
    char title[256] = "", cls[256] = "";
    GetWindowTextA(w, title, sizeof title);
    GetClassNameA(w, cls, sizeof cls);
    /* окно может быть скрыто (W3SIM_QUIET=2: игра не показывает окно на рабочем столе) */
    printf("window %p class='%s' title='%s'\n", (void *)w, cls, title);
    if (strstr(title, "Warcraft") || strstr(cls, "Warcraft")) {
        int n = (int)p, i;
        for (i = 0; i < n; i++) {
            PostMessageA(w, WM_KEYDOWN, VK_SPACE, 0x00390001);
            PostMessageA(w, WM_CHAR, ' ', 0x00390001);
            PostMessageA(w, WM_KEYUP, VK_SPACE, 0xC0390001);
            PostMessageA(w, WM_LBUTTONDOWN, MK_LBUTTON, MAKELPARAM(400, 300));
            PostMessageA(w, WM_LBUTTONUP, 0, MAKELPARAM(400, 300));
            Sleep(300);
        }
        printf("sent %d key presses\n", n);
    }
    return TRUE;
}
int main(int argc, char **argv) {
    EnumWindows(each, argc > 1 ? atoi(argv[1]) : 3);
    return 0;
}
