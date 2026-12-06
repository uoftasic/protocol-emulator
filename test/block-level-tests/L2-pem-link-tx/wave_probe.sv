// Waveform dump for the TX bench: built in only with WAVES=1 (second top via -s).
`timescale 1ns / 1ps
module pem_link_waves;
    initial begin
        $dumpfile("pem_link.fst");
        $dumpvars(0, pem_link);
    end
endmodule
