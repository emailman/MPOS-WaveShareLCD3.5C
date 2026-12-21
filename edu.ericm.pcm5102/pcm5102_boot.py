# Boot service: add an external PCM5102 I2S DAC as MPOS's default audio output
# on the Waveshare ESP32-S3-Touch-LCD-3.5C.
#
# The board's onboard speaker path (ES8311 -> amp -> SPK) is silent on this unit,
# so audio goes to a PCM5102 module on the only header pins the camera and SD card
# leave free:
#   BCK  -> TX (GPIO 43)    UART0 TX; taken over from the UART REPL (mpremote uses USB)
#   DIN  -> RX (GPIO 44)    UART0 RX
#   LRCK -> GPIO 0          BOOT strapping pin; don't press BOOT during playback
#   SCK  -> GND             no MCLK: the PCM5102 uses its internal PLL
# Module straps: FLT/DEMP/FMT -> AGND, XSMT -> A3V3 (unmuted).
#
# The ES8311 "Speaker" output stays registered, so it can still be chosen in
# Settings > Audio; this service only changes the default.

import logging
from mpos.app.service import Service
from mpos import AudioManager

logger = logging.getLogger("edu.ericm.pcm5102")

NAME = "PCM5102"
PIN_BCK = 43
PIN_LRCK = 0
PIN_DIN = 44


class PCM5102BootService(Service):

    def onStart(self, intent=None):
        try:
            out = AudioManager.find_output_by_name(NAME)
            if out is None:
                out = AudioManager.Output(
                    name=NAME,
                    kind="i2s",
                    channels=1,
                    i2s_pins={"sck": PIN_BCK, "ws": PIN_LRCK, "sd": PIN_DIN},
                )
                AudioManager.add(out)
                out = AudioManager.find_output_by_name(NAME) or out
            AudioManager.set_default_output(out)
            logger.info("PCM5102 registered (BCK %d, LRCK %d, DIN %d) and set as default output",
                        PIN_BCK, PIN_LRCK, PIN_DIN)
        except Exception as e:
            logger.error("PCM5102 boot service failed: %s", e)
