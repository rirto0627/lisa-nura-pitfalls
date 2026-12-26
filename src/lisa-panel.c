/* lisa on-device panel: USW-style face. Draws panel.txt written by lisa-agent; writes only small command files. */
#include <gtk/gtk.h>
#include <glib-unix.h>
#include <math.h>
#include <string.h>
#include <stdlib.h>
#define EDGE "/run/lisa/edge"
#define UI EDGE "/ui"
#define W 1200.0
#define H 540.0
enum { HOME, NET, PERF, LINK, BOX, DEV };
enum { A_NONE, A_NET, A_PERF, A_LINK, A_BOX, A_KNOB, A_PAIR, A_ZH, A_EN, A_REBOOT, A_SHUTDOWN, A_SLIDER };
static GtkWidget *top_win, *area;
static GHashTable *kv;
static char *boxes[8]; static int nbox, view, armed, lang, bright = 60, sliding;
static gint64 armed_at; static double px, py;
static char seq[24]; static gint64 seq_at; static int stale, shift_x, shift_y;
static struct { double x, y, w, h; int a; } hit[24]; static int nhit;

static const char *V(const char *k) { const char *v = g_hash_table_lookup(kv, k); return v ? v : ""; }
static const char *L(const char *zh, const char *en) { return lang ? en : zh; }
static void put(const char *name, const char *val) { char *p = g_strdup_printf(UI "/%s", name); g_file_set_contents(p, val, -1, NULL); g_free(p); }
static int slurp_int(const char *path, int def) { char *s = NULL; if (g_file_get_contents(path, &s, NULL, NULL)) { def = atoi(s); g_free(s); } return def; }

static void load(void) {
    char *s = NULL;
    g_hash_table_remove_all(kv);
    for (int i = 0; i < nbox; i++) g_free(boxes[i]);
    nbox = 0;
    if (g_file_get_contents(EDGE "/panel.txt", &s, NULL, NULL)) {
        char **lines = g_strsplit(s, "\n", -1);
        for (int i = 0; lines[i]; i++) {
            char *eq = strchr(lines[i], '=');
            if (!eq) continue;
            *eq = 0;
            if (!strcmp(lines[i], "c")) { if (nbox < 8) boxes[nbox++] = g_strdup(eq + 1); }
            else g_hash_table_insert(kv, g_strdup(lines[i]), g_strdup(eq + 1));
        }
        g_strfreev(lines);
        g_free(s);
    }
    gint64 now = g_get_monotonic_time(); /* not the file time: the wall clock jumps */
    if (!seq_at || strcmp(seq, V("seq"))) { g_strlcpy(seq, V("seq"), sizeof seq); seq_at = now; }
    stale = now - seq_at > 15 * G_USEC_PER_SEC;
    lang = slurp_int(UI "/lang", 0) == 1;
    if (!sliding) bright = CLAMP(slurp_int(UI "/brightness", 60), 10, 100);
}

static void color(cairo_t *cr, unsigned rgb) { cairo_set_source_rgb(cr, (rgb >> 16) / 255.0, ((rgb >> 8) & 255) / 255.0, (rgb & 255) / 255.0); }
#define FG 0xf2f6fc
#define MUTE 0xa9b7ca
#define BLUE 0x5aa2ff
#define RULE 0x22334d
static unsigned level_color(const char *s) { return !strcmp(s, "ok") ? 0x35d08a : !strcmp(s, "warn") ? 0xffae35 : !strcmp(s, "bad") ? 0xff5a66 : 0x8593a8; }

/* align: 0 left, 1 centre, 2 right; y is the vertical centre */
static void text(cairo_t *cr, double x, double y, int align, int size, int bold, unsigned c, const char *s) {
    PangoLayout *l = pango_cairo_create_layout(cr);
    PangoFontDescription *f = pango_font_description_from_string("DejaVu Sans, WenQuanYi Zen Hei");
    pango_font_description_set_absolute_size(f, size * PANGO_SCALE);
    pango_font_description_set_weight(f, bold ? PANGO_WEIGHT_BOLD : PANGO_WEIGHT_NORMAL);
    pango_layout_set_font_description(l, f);
    pango_layout_set_text(l, s, -1);
    pango_layout_set_width(l, 800 * PANGO_SCALE);
    pango_layout_set_ellipsize(l, PANGO_ELLIPSIZE_END);
    int w, h;
    pango_layout_get_pixel_size(l, &w, &h);
    pango_layout_set_width(l, -1);
    if (w > 0) pango_layout_set_width(l, (w + 2) * PANGO_SCALE);
    color(cr, c);
    cairo_move_to(cr, x - (align == 1 ? w / 2.0 : align == 2 ? w : 0), y - h / 2.0);
    pango_cairo_show_layout(cr, l);
    pango_font_description_free(f);
    g_object_unref(l);
}
static void line(cairo_t *cr, double x1, double y1, double x2, double y2, unsigned c, double w) { color(cr, c); cairo_set_line_width(cr, w); cairo_move_to(cr, x1, y1); cairo_line_to(cr, x2, y2); cairo_stroke(cr); }
static void rrect(cairo_t *cr, double x, double y, double w, double h, double r) {
    cairo_new_sub_path(cr);
    cairo_arc(cr, x + w - r, y + r, r, -G_PI / 2, 0); cairo_arc(cr, x + w - r, y + h - r, r, 0, G_PI / 2);
    cairo_arc(cr, x + r, y + h - r, r, G_PI / 2, G_PI); cairo_arc(cr, x + r, y + r, r, G_PI, 3 * G_PI / 2);
    cairo_close_path(cr);
}
static void target(double x, double y, double w, double h, int a) { if (nhit < 24) { hit[nhit].x = x; hit[nhit].y = y; hit[nhit].w = w; hit[nhit].h = h; hit[nhit++].a = a; } }
static void button(cairo_t *cr, double x, double y, double w, const char *label, int a, int on, int danger) {
    rrect(cr, x, y, w, 72, 12);
    if (on) { color(cr, 0x1f6fe5); cairo_fill(cr); } else { color(cr, danger ? 0xa13a44 : 0x34507a); cairo_set_line_width(cr, 2); cairo_stroke(cr); }
    text(cr, x + w / 2, y + 36, 1, 24, 0, danger && !on ? 0xff8d96 : FG, label);
    target(x, y, w, 72, a);
}
static void icon(cairo_t *cr, double x, double y, int kind) {
    cairo_save(cr); cairo_translate(cr, x, y); cairo_scale(cr, 3.2, 3.2); color(cr, BLUE);
    cairo_set_line_width(cr, 1.5); cairo_set_line_cap(cr, CAIRO_LINE_CAP_ROUND); cairo_set_line_join(cr, CAIRO_LINE_JOIN_ROUND);
    if (kind == NET) { cairo_rectangle(cr, 4, 4, 16, 16); cairo_move_to(cr, 8, 20); cairo_line_to(cr, 8, 15); cairo_line_to(cr, 10, 15); cairo_line_to(cr, 10, 13); cairo_line_to(cr, 14, 13); cairo_line_to(cr, 14, 15); cairo_line_to(cr, 16, 15); cairo_line_to(cr, 16, 20); for (int i = 8; i <= 16; i += 3) { cairo_move_to(cr, i, 7); cairo_line_to(cr, i, 9); } }
    else if (kind == PERF) { cairo_rectangle(cr, 4, 11, 3.5, 9); cairo_rectangle(cr, 10.2, 4, 3.5, 16); cairo_rectangle(cr, 16.5, 14, 3.5, 6); }
    else if (kind == LINK) { rrect(cr, 2.5, 4, 19, 13, 1.5); cairo_move_to(cr, 8, 21); cairo_line_to(cr, 16, 21); cairo_move_to(cr, 12, 17); cairo_line_to(cr, 12, 21); cairo_move_to(cr, 6.5, 8.5); cairo_line_to(cr, 9, 10.5); cairo_line_to(cr, 6.5, 12.5); cairo_move_to(cr, 11, 13); cairo_line_to(cr, 15, 13); }
    else { cairo_move_to(cr, 12, 2.5); cairo_line_to(cr, 20.5, 7.2); cairo_line_to(cr, 20.5, 16.8); cairo_line_to(cr, 12, 21.5); cairo_line_to(cr, 3.5, 16.8); cairo_line_to(cr, 3.5, 7.2); cairo_close_path(cr); cairo_move_to(cr, 3.5, 7.2); cairo_line_to(cr, 12, 12); cairo_line_to(cr, 20.5, 7.2); cairo_move_to(cr, 12, 12); cairo_line_to(cr, 12, 21.5); }
    cairo_stroke(cr); cairo_restore(cr);
}
static void knob(cairo_t *cr) {
    double cx = view ? 118 : 600, cy = 270;
    unsigned c = level_color(V("level"));
    cairo_pattern_t *g = cairo_pattern_create_radial(cx, cy, 86, cx, cy, 130);
    cairo_pattern_add_color_stop_rgba(g, 0, (c >> 16) / 255.0, ((c >> 8) & 255) / 255.0, (c & 255) / 255.0, .45);
    cairo_pattern_add_color_stop_rgba(g, 1, 0, 0, 0, 0);
    cairo_set_source(cr, g); cairo_arc(cr, cx, cy, 130, 0, 2 * G_PI); cairo_fill(cr); cairo_pattern_destroy(g);
    color(cr, c); cairo_arc(cr, cx, cy, 99, 0, 2 * G_PI); cairo_fill(cr);
    color(cr, 0x000000); cairo_arc(cr, cx, cy, 95, 0, 2 * G_PI); cairo_fill(cr);
    color(cr, 0xe6ebf2); cairo_arc(cr, cx, cy, 86, 0, 2 * G_PI); cairo_fill(cr);
    if (view) {
        line(cr, cx + 9, cy - 42, cx - 9, cy - 22, 0x0e1828, 5); line(cr, cx - 9, cy - 22, cx + 9, cy - 2, 0x0e1828, 5);
        text(cr, cx, cy + 30, 1, 24, 1, 0x0e1828, L("返回", "Back"));
    } else if (atoi(V("issues"))) {
        line(cr, cx, cy - 42, cx, cy - 10, 0x0e1828, 6); color(cr, 0x0e1828); cairo_arc(cr, cx, cy + 4, 4, 0, 2 * G_PI); cairo_fill(cr);
        char *s = g_strdup_printf(L("%s 項異常", "%s issues"), V("issues"));
        text(cr, cx, cy + 40, 1, 23, 1, 0x0e1828, s); g_free(s);
    } else {
        line(cr, cx - 22, cy - 24, cx - 6, cy - 8, 0x0e1828, 6); line(cr, cx - 6, cy - 8, cx + 24, cy - 40, 0x0e1828, 6);
        text(cr, cx, cy + 34, 1, 23, 1, 0x0e1828, L("一切正常", "All normal"));
    }
    target(cx - 100, cy - 100, 200, 200, A_KNOB);
}
static void row(cairo_t *cr, double y, const char *k, const char *v, unsigned dot) {
    line(cr, 256, y, 1156, y, RULE, 1);
    text(cr, 256, y + 30, 0, 24, 0, MUTE, k);
    text(cr, 1156, y + 30, 2, 24, 0, FG, v);
    if (dot) { PangoLayout *l = gtk_widget_create_pango_layout(area, v); PangoFontDescription *f = pango_font_description_from_string("DejaVu Sans, WenQuanYi Zen Hei"); pango_font_description_set_absolute_size(f, 24 * PANGO_SCALE); pango_layout_set_font_description(l, f); int w; pango_layout_get_pixel_size(l, &w, NULL); color(cr, dot); cairo_arc(cr, 1156 - w - 18, y + 30, 7, 0, 2 * G_PI); cairo_fill(cr); pango_font_description_free(f); g_object_unref(l); }
}
static char *tmp[24]; static int ntmp;
static const char *F(const char *fmt, ...) { va_list ap; va_start(ap, fmt); if (ntmp >= 24) ntmp = 0; g_free(tmp[ntmp]); tmp[ntmp] = g_strdup_vprintf(fmt, ap); va_end(ap); return tmp[ntmp++]; }
static const char *or_na(const char *v) { return *v ? v : L("無法取得", "Unavailable"); }

static void draw_qr(cairo_t *cr, double x, double y, double size) {
    char *s = NULL;
    if (!g_file_get_contents(EDGE "/qr.txt", &s, NULL, NULL)) return;
    char **rows = g_strsplit(g_strstrip(s), "\n", -1);
    int n = g_strv_length(rows);
    if (n > 10) {
        rrect(cr, x, y, size, size, 8); color(cr, 0xffffff); cairo_fill(cr);
        double m = floor((size - 28) / n), o = (size - m * n) / 2;
        color(cr, 0x000000);
        for (int r = 0; r < n; r++) for (int c = 0; rows[r][c]; c++) if (rows[r][c] == '1') cairo_rectangle(cr, x + o + c * m, y + o + r * m, m, m);
        cairo_fill(cr);
    }
    g_strfreev(rows); g_free(s);
}

static void paint(cairo_t *cr) {
    nhit = 0; ntmp = 0;
    color(cr, 0x000000); cairo_paint(cr);
    if (stale) { text(cr, W / 2, H / 2, 1, 40, 1, MUTE, L("無法取得", "Unavailable")); return; }
    if (view == HOME) {
        cairo_pattern_t *g = cairo_pattern_create_radial(600, 270, 90, 600, 270, 600);
        cairo_pattern_add_color_stop_rgba(g, 0, .235, .549, 1, 1); cairo_pattern_add_color_stop_rgba(g, 1, .235, .549, 1, 0);
        cairo_set_source(cr, g); cairo_set_line_width(cr, 2.5);
        cairo_move_to(cr, 0, 270); cairo_line_to(cr, 480, 270); cairo_move_to(cr, 720, 270); cairo_line_to(cr, W, 270);
        cairo_move_to(cr, 600, 0); cairo_line_to(cr, 600, 150); cairo_move_to(cr, 600, 390); cairo_line_to(cr, 600, H); cairo_stroke(cr);
        for (int i = 0; i < 4; i++) { cairo_arc(cr, 600, 270, 136, i * G_PI / 2 + .24, i * G_PI / 2 + 1.33); cairo_stroke(cr); }
        cairo_pattern_destroy(g);
        int running = 0, bad = 0;
        for (int i = 0; i < nbox; i++) { running += g_str_has_suffix(boxes[i], "|ok"); bad += g_str_has_suffix(boxes[i], "|bad"); }
        const char *title[] = { L("網路", "Network"), L("效能", "Performance"), L("連線管理", "Connect"), L("容器", "Containers") };
        const char *sub[] = { *V("ip") ? V("ip") : L("未連線", "Offline"),
            F("CPU %s%%%s%s%s", V("cpu"), *V("temp") ? ", " : "", V("temp"), *V("temp") ? " °C" : ""),
            L("網頁與 SSH", "Web and SSH"),
            !atoi(V("docker")) ? L("Docker 未執行", "Docker is not running") : F(L("%d 執行中，%d 異常", "%d running, %d failed"), running, bad) };
        const int kind[] = { NET, PERF, LINK, BOX };
        for (int i = 0; i < 4; i++) {
            int right = i & 1; double y = i < 2 ? 135 : 405;
            icon(cr, right ? 1064 : 60, y - 38, kind[i]);
            text(cr, right ? 1040 : 160, y - 16, right ? 2 : 0, 32, 1, FG, title[i]);
            text(cr, right ? 1040 : 160, y + 26, right ? 2 : 0, 23, 0, MUTE, sub[i]);
            target(right ? 600 : 0, i < 2 ? 0 : 270, 600, 270, A_NET + i);
        }
    } else if (view == NET) {
        text(cr, 256, 74, 0, 32, 1, FG, L("網路", "Network"));
        text(cr, 256, 142, 0, 58, 1, FG, *V("ip") ? V("ip") : L("未連線", "Offline"));
        row(cr, 200, "Wi-Fi", or_na(V("ssid")), *V("ip") ? 0x35d08a : 0xff5a66);
        row(cr, 266, L("訊號", "Signal"), *V("rssi") ? F("%s MHz, %s dBm", V("freq"), V("rssi")) : or_na(""), 0);
        row(cr, 332, L("下載／上傳", "Down / Up"), F("%s / %s Mbps", V("down"), V("up")), 0);
        row(cr, 398, "USB", "169.254.42.1", atoi(V("usb")) ? 0x35d08a : 0x8593a8);
    } else if (view == PERF) {
        text(cr, 256, 74, 0, 32, 1, FG, L("效能", "Performance"));
        const char *n[] = { "CPU", L("記憶體", "Memory"), L("儲存", "Storage"), L("溫度", "Temp") };
        double mt = atof(V("memt")), dt = atof(V("diskt"));
        double frac[] = { atof(V("cpu")) / 100, mt ? atof(V("mem")) / mt : 0, dt ? atof(V("disk")) / dt : 0, atof(V("temp")) / 100 };
        const char *val[] = { F("%s%%", V("cpu")), F("%s / %s GB", V("mem"), V("memt")), F("%s / %s GB", V("disk"), V("diskt")), *V("temp") ? F("%s °C", V("temp")) : or_na("") };
        for (int i = 0; i < 4; i++) {
            double y = 128 + i * 92;
            line(cr, 256, y, 1156, y, RULE, 1);
            text(cr, 256, y + 46, 0, 24, 0, MUTE, n[i]); text(cr, 410, y + 46, 0, 30, 1, FG, val[i]);
            rrect(cr, 760, y + 40, 396, 12, 6); color(cr, 0x1a2638); cairo_fill(cr);
            if (frac[i] > .02) { rrect(cr, 760, y + 40, 396 * MIN(frac[i], 1), 12, 6); color(cr, 0x3c8cff); cairo_fill(cr); }
        }
    } else if (view == LINK) {
        draw_qr(cr, 256, 134, 272);
        const char *ip = *V("ip") ? V("ip") : "169.254.42.1";
        text(cr, 570, 96, 0, 30, 1, FG, L("用手機或電腦管理", "Manage from another device"));
        line(cr, 570, 134, 1156, 134, RULE, 1); text(cr, 570, 166, 0, 24, 0, MUTE, L("網頁", "Web")); text(cr, 1156, 166, 2, 24, 0, FG, F("https://%s", ip));
        line(cr, 570, 198, 1156, 198, RULE, 1); text(cr, 570, 230, 0, 24, 0, MUTE, "SSH"); text(cr, 1156, 230, 2, 24, 0, FG, F("root@%s", ip));
        line(cr, 570, 262, 1156, 262, RULE, 1); text(cr, 570, 294, 0, 20, 0, MUTE, L("憑證指紋", "Certificate")); text(cr, 1156, 294, 2, 18, 0, FG, V("fp"));
        line(cr, 570, 326, 1156, 326, RULE, 1);
        if (*V("pair")) { text(cr, 570, 374, 0, 22, 0, MUTE, L("配對碼，60 秒內有效", "Pairing code, 60 seconds")); text(cr, 1156, 374, 2, 46, 1, FG, V("pair")); }
        else button(cr, 570, 342, 300, L("顯示配對碼", "Show pairing code"), A_PAIR, 0, 0);
    } else if (view == BOX) {
        text(cr, 256, 56, 0, 32, 1, FG, L("容器", "Containers"));
        if (!nbox) text(cr, 256, 150, 0, 24, 0, MUTE, atoi(V("docker")) ? L("還沒有容器。到網頁部署第一個。", "No containers yet. Deploy one from the web.") : L("Docker 未執行", "Docker is not running"));
        for (int i = 0; i < nbox && i < 6; i++) {
            char **p = g_strsplit(boxes[i], "|", 2);
            const char *s = p[1] ? p[1] : "off";
            row(cr, 92 + i * 66, p[0], !strcmp(s, "ok") ? L("執行中", "Running") : !strcmp(s, "bad") ? L("異常", "Failed") : L("停止", "Stopped"), level_color(s));
            g_strfreev(p);
        }
        if (nbox > 6) text(cr, 256, 508, 0, 22, 0, MUTE, F(L("另有 %d 個，請看網頁", "%d more on the web"), nbox - 6));
    } else {
        text(cr, 256, 62, 0, 32, 1, FG, V("name"));
        line(cr, 256, 104, 1156, 104, RULE, 1);
        const char *al = lang ? V("alert_en") : V("alert_zh");
        if (*al) { color(cr, level_color(V("level"))); cairo_arc(cr, 265, 134, 7, 0, 2 * G_PI); cairo_fill(cr); text(cr, 284, 134, 0, 24, 0, FG, al); }
        else text(cr, 256, 134, 0, 24, 0, MUTE, L("沒有待處理事件", "No open events"));
        line(cr, 256, 166, 1156, 166, RULE, 1); text(cr, 256, 214, 0, 24, 0, MUTE, L("語言", "Language"));
        button(cr, 782, 178, 184, "繁體中文", A_ZH, !lang, 0); button(cr, 978, 178, 178, "English", A_EN, lang, 0);
        line(cr, 256, 266, 1156, 266, RULE, 1); text(cr, 256, 314, 0, 24, 0, MUTE, F(L("亮度 %d%%", "Brightness %d%%"), bright));
        rrect(cr, 676, 308, 480, 12, 6); color(cr, 0x1a2638); cairo_fill(cr);
        double f = (bright - 10) / 90.0;
        rrect(cr, 676, 308, 12 + 468 * f, 12, 6); color(cr, 0x3c8cff); cairo_fill(cr); cairo_arc(cr, 682 + 468 * f, 314, 18, 0, 2 * G_PI); cairo_fill(cr);
        target(650, 276, 530, 76, A_SLIDER);
        line(cr, 256, 366, 1156, 366, RULE, 1); text(cr, 256, 414, 0, 24, 0, MUTE, L("電源", "Power"));
        button(cr, 646, 378, 250, armed == A_REBOOT ? L("再按一次確認", "Tap to confirm") : L("重新開機", "Restart"), A_REBOOT, 0, 1);
        button(cr, 906, 378, 250, armed == A_SHUTDOWN ? L("再按一次確認", "Tap to confirm") : L("關機", "Shut down"), A_SHUTDOWN, 0, 1);
    }
    knob(cr);
}

static gboolean on_draw(GtkWidget *w, cairo_t *cr, gpointer u) {
    (void)u;
    double sx = gtk_widget_get_allocated_width(w) / W, sy = gtk_widget_get_allocated_height(w) / H, s = MIN(sx, sy);
    color(cr, 0); cairo_paint(cr);
    /* burn-in: move everything 0-4 px, one step a minute; to_virtual() undoes the same shift */
    int minute = g_get_monotonic_time() / (60 * G_USEC_PER_SEC);
    shift_x = minute % 5; shift_y = (minute / 5) % 5;
    cairo_translate(cr, shift_x, shift_y);
    cairo_translate(cr, (gtk_widget_get_allocated_width(w) - W * s) / 2, (gtk_widget_get_allocated_height(w) - H * s) / 2);
    cairo_scale(cr, s, s);
    paint(cr);
    return TRUE;
}
static void to_virtual(double *x, double *y) {
    double w = gtk_widget_get_allocated_width(area), h = gtk_widget_get_allocated_height(area), s = MIN(w / W, h / H);
    *x = (*x - shift_x - (w - W * s) / 2) / s; *y = (*y - shift_y - (h - H * s) / 2) / s;
}
static int find(double x, double y) { for (int i = nhit - 1; i >= 0; i--) if (x >= hit[i].x && x <= hit[i].x + hit[i].w && y >= hit[i].y && y <= hit[i].y + hit[i].h) return hit[i].a; return A_NONE; }
static void slide(double x) { bright = CLAMP((int)lround(10 + (x - 682) / 468 * 90), 10, 100); char b[8]; g_snprintf(b, sizeof b, "%d", bright); put("brightness", b); gtk_widget_queue_draw(area); }

static int blanked;
static gboolean on_press(GtkWidget *w, GdkEventButton *e, gpointer u) {
    (void)w; (void)u;
    px = e->x; py = e->y; to_virtual(&px, &py);
    blanked = !strcmp(V("screen"), "0");
    put("touch", "1");
    if (!blanked && find(px, py) == A_SLIDER) { sliding = 1; slide(px); }
    return TRUE;
}
static gboolean on_motion(GtkWidget *w, GdkEventMotion *e, gpointer u) {
    (void)w; (void)u;
    if (sliding) { double x = e->x, y = e->y; to_virtual(&x, &y); slide(x); }
    return TRUE;
}
static gboolean on_release(GtkWidget *wd, GdkEventButton *e, gpointer u) {
    (void)wd; (void)u;
    double x = e->x, y = e->y; to_virtual(&x, &y);
    if (blanked) return TRUE; /* the first tap only wakes the screen */
    if (sliding) { sliding = 0; return TRUE; }
    double dx = x - px, dy = y - py;
    int old = view;
    if (view >= NET && view <= BOX && fabs(dx) >= 70 && fabs(dx) >= 1.5 * fabs(dy)) {
        view = CLAMP(view + (dx < 0 ? 1 : -1), NET, BOX);
        g_print("dashboard_touch=swipe page=%d\n", view);
    } else if (fabs(dx) < 24 && fabs(dy) < 24) {
        int a = find(x, y);
        if (a >= A_NET && a <= A_BOX) view = NET + a - A_NET;
        else if (a == A_KNOB) view = view ? HOME : DEV;
        else if (a == A_PAIR) put("cmd", "pair");
        else if (a == A_ZH || a == A_EN) { lang = a == A_EN; put("lang", lang ? "1" : "0"); }
        else if (a == A_REBOOT || a == A_SHUTDOWN) {
            if (armed == a) { put("cmd", a == A_REBOOT ? "reboot" : "shutdown"); armed = 0; }
            else { armed = a; armed_at = g_get_monotonic_time(); }
        }
        g_print("dashboard_touch=tap action=%d page=%d\n", a, view);
    }
    if (view != old) armed = 0;
    fflush(stdout);
    gtk_widget_queue_draw(area);
    return TRUE;
}
static gboolean tick(gpointer u) {
    (void)u;
    load();
    if (armed && g_get_monotonic_time() - armed_at > 4 * G_USEC_PER_SEC) armed = 0;
    if (stale || strcmp(V("screen"), "0")) gtk_widget_queue_draw(area); /* nothing to draw while blanked */
    return G_SOURCE_CONTINUE;
}
static gboolean on_usr1(gpointer u) {
    (void)u;
    int w = gtk_widget_get_allocated_width(top_win), h = gtk_widget_get_allocated_height(top_win);
    cairo_surface_t *s = cairo_image_surface_create(CAIRO_FORMAT_RGB24, w, h);
    cairo_t *cr = cairo_create(s);
    gtk_widget_draw(top_win, cr);
    cairo_destroy(cr);
    cairo_status_t st = cairo_surface_write_to_png(s, UI "/screen.png.tmp");
    if (st == CAIRO_STATUS_SUCCESS) rename(UI "/screen.png.tmp", UI "/screen.png");
    cairo_surface_destroy(s);
    g_print("dashboard_debug=screenshot %dx%d page=%d status=%d\n", w, h, view, st);
    fflush(stdout);
    return G_SOURCE_CONTINUE;
}
static void mapped(GtkWidget *w, gpointer u) {
    (void)w; (void)u;
    g_print("dashboard_stage=gtk_wayland_mapped nonroot_uid=%d layout=panel lang=%s\n", (int)getuid(), lang ? "en" : "zh-TW");
    fflush(stdout);
}
int main(int argc, char **argv) {
    gtk_init(&argc, &argv);
    kv = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, g_free);
    load();
    top_win = gtk_window_new(GTK_WINDOW_TOPLEVEL);
    area = gtk_drawing_area_new();
    gtk_container_add(GTK_CONTAINER(top_win), area);
    gtk_widget_add_events(area, GDK_BUTTON_PRESS_MASK | GDK_BUTTON_RELEASE_MASK | GDK_POINTER_MOTION_MASK | GDK_TOUCH_MASK);
    g_signal_connect(area, "draw", G_CALLBACK(on_draw), NULL);
    g_signal_connect(area, "button-press-event", G_CALLBACK(on_press), NULL);
    g_signal_connect(area, "button-release-event", G_CALLBACK(on_release), NULL);
    g_signal_connect(area, "motion-notify-event", G_CALLBACK(on_motion), NULL);
    g_signal_connect(top_win, "map", G_CALLBACK(mapped), NULL);
    g_signal_connect(top_win, "destroy", G_CALLBACK(gtk_main_quit), NULL);
    g_timeout_add_seconds(1, tick, NULL);
    g_unix_signal_add(SIGUSR1, on_usr1, NULL);
    gtk_window_set_decorated(GTK_WINDOW(top_win), FALSE); /* client decorations need icons we do not ship */
    gtk_window_fullscreen(GTK_WINDOW(top_win));
    gtk_widget_show_all(top_win);
    gtk_main();
    return 0;
}
