#include "pem_net.h"

#include <string.h>

static void swap(uint8_t *a, uint8_t *b, size_t n)
{
    for (; n; n--, a++, b++) {
        uint8_t t = *a;
        *a = *b;
        *b = t;
    }
}

size_t pem_net_reply(const pem_net_host_t *host, uint8_t *frame, size_t len)
{
    static const uint8_t arp_request[] = {0x08, 0x06, 0, 1, 0x08, 0, 6, 4, 0, 1};
    uint8_t *ip = frame + 14, *body = ip + 20;
    size_t result = 0;

    if (len >= 42 && memcmp(frame + 12, arp_request, sizeof arp_request) == 0) {
        if (memcmp(frame + 38, host->ip, 4) != 0)
            return 0;
        frame[21] = 2;                          /* reply */
        memcpy(frame + 32, frame + 22, 10);     /* the sender becomes the target */
        memcpy(frame + 22, host->mac, 6);
        memcpy(frame + 28, host->ip, 4);
        result = 42;
    } else if (len >= 42 && frame[12] == 0x08 && frame[13] == 0 && ip[0] == 0x45 &&
               !(ip[6] & 0x3F) && !ip[7] && memcmp(ip + 16, host->ip, 4) == 0 &&
               memcmp(frame, host->mac, 6) == 0) {
        size_t total = (size_t)ip[2] << 8 | ip[3];
        if (total < 28 || total + 14 > len)
            return 0;
        if (ip[9] == 1 && body[0] == 8 && body[1] == 0) {
            /* echo request 8 to reply 0: the checksum grows by 0x0800, with end-around carry */
            uint32_t sum = ((uint32_t)body[2] << 8 | body[3]) + 0x0800u;
            sum = (sum & 0xFFFFu) + (sum >> 16);
            body[0] = 0;
            body[2] = (uint8_t)(sum >> 8);
            body[3] = (uint8_t)sum;
        } else if (ip[9] == 17 && body[2] == 0 && body[3] == 7 && !(body[0] == 0 && body[1] == 7)) {
            swap(body, body + 2, 2);
        } else {
            return 0;
        }
        swap(ip + 12, ip + 16, 4);              /* swapping leaves the checksums as they are */
        result = total + 14;
    }
    if (result) {
        memcpy(frame, frame + 6, 6);
        memcpy(frame + 6, host->mac, 6);
    }
    return result;
}
