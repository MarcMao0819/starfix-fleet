// Private tmux PTY fixture. Its actual foreground executable is named by the test.
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <termios.h>
#include <unistd.h>

static char report_mode[] = "\033[?1006h";

static void change_mode(int signal) {
    if (signal == SIGUSR1) write(1, report_mode, sizeof(report_mode) - 1);
    else write(1, "\033[?1049l", 8);
}

int main(int argc, char **argv) {
    if (argc != 5 || strlen(argv[3]) != 4) return 1;
    memcpy(report_mode + 3, argv[3], 4);
    FILE *log = fopen(argv[1], "wb");
    struct termios raw;
    if (!log || tcgetattr(0, &raw)) return 1;
    cfmakeraw(&raw);
    if (tcsetattr(0, TCSANOW, &raw)) return 1;
    signal(SIGUSR1, change_mode);
    signal(SIGUSR2, change_mode);
    setbuf(stdout, NULL);
    setbuf(log, NULL);
    if (!strcmp(argv[4], "alternate")) printf("\033[?1049h");
    else for (int row = 0; row < 80; row++) printf("history %d\r\n", row);
    printf("%s", argv[2]);

    char draft[128] = "pending draft";
    char escape[64] = "";
    size_t used = 0;
    unsigned checkpoints = 0;
    int page = 0;
    printf("\033[Hpage=%d check=%u draft=%s", page, checkpoints, draft);
    unsigned char byte;
    while (read(0, &byte, 1) == 1) {
        // A test-only fence on this same PTY acknowledges every preceding byte.
        if (byte == 0x1d) {
            checkpoints++;
        } else {
            fputc(byte, log);
            if (byte == 0x1b || used) {
                if (byte == 0x1b) used = 0;
                escape[used++] = byte;
                escape[used] = '\0';
                if (used == sizeof(escape) - 1 || (used > 2 && byte >= 0x40 && byte <= 0x7e)) {
                    if (!strcmp(escape, "\033[5~")) page++;
                    else if (!strcmp(escape, "\033[6~")) page--;
                    else if (!strcmp(escape, "\033[A") || !strcmp(escape, "\033[B")) strcpy(draft, "old input");
                    used = 0;
                }
            } else if (byte >= ' ' && strlen(draft) < sizeof(draft) - 1) {
                size_t end = strlen(draft);
                draft[end] = byte;
                draft[end + 1] = '\0';
            }
        }
        printf("\033[H\033[Kpage=%d check=%u draft=%s", page, checkpoints, draft);
    }
    return 0;
}
