/* Just enough of a network host to answer: ARP, ping and UDP echo (port 7) over IPv4. Plain C99. */
#ifndef PEM_NET_H
#define PEM_NET_H

#include <stddef.h>
#include <stdint.h>

typedef struct {
    uint8_t mac[6], ip[4];
} pem_net_host_t;

/* If the frame (without FCS) is a request to the host, turn it into the answer, in place, and return
 * its length. 0: no answer. Fragments and IP options are ignored. */
size_t pem_net_reply(const pem_net_host_t *host, uint8_t *frame, size_t len);

#endif
