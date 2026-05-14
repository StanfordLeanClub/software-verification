/*
 * JSON-IPC harness for gcd().
 *
 * Input  (one JSON line per call):  [a, b]
 *   - two integers in [INT32_MIN+1, INT32_MAX]
 * Output (one JSON line per call):  <int>
 *
 * Reads until EOF. Errors emit "PARSE_ERROR: ..." JSON strings rather
 * than crashing; one bad input does not tear down the process.
 *
 * Symmetric with the Lean runner so the oracle can drive both via the
 * same subprocess + stdin/stdout protocol.
 */

#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

extern int32_t gcd(int32_t a, int32_t b);

/* Minimal JSON-array-of-two-ints parser: "[a, b]" with optional
 * whitespace. Returns 0 on success, nonzero on parse failure. */
static int parse_pair(const char *line, int32_t *out_a, int32_t *out_b) {
    const char *p = line;
    while (*p == ' ' || *p == '\t') p++;
    if (*p != '[') return 1;
    p++;
    char *end;
    long va = strtol(p, &end, 10);
    if (end == p) return 2;
    p = end;
    while (*p == ' ' || *p == '\t' || *p == ',') p++;
    long vb = strtol(p, &end, 10);
    if (end == p) return 3;
    p = end;
    while (*p == ' ' || *p == '\t') p++;
    if (*p != ']') return 4;
    if (va < INT32_MIN || va > INT32_MAX) return 5;
    if (vb < INT32_MIN || vb > INT32_MAX) return 6;
    *out_a = (int32_t)va;
    *out_b = (int32_t)vb;
    return 0;
}

int main(void) {
    char line[256];
    while (fgets(line, sizeof line, stdin) != NULL) {
        size_t n = strlen(line);
        if (n > 0 && line[n-1] == '\n') line[n-1] = '\0';
        if (line[0] == '\0') break;
        int32_t a, b;
        int rc = parse_pair(line, &a, &b);
        if (rc != 0) {
            printf("\"PARSE_ERROR: rc=%d\"\n", rc);
            fflush(stdout);
            continue;
        }
        int32_t r = gcd(a, b);
        printf("%d\n", r);
        fflush(stdout);
    }
    return 0;
}
