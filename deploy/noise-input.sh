#!/bin/sh
# Stands in for rtl_airband in the smoke test: feeds it /dev/urandom instead of a dongle.
# Called as: rtl_airband -F -e -c CONFIG
sed -e 's/type = "rtlsdr";/type = "file"; filepath = "\/dev\/urandom"; speedup_factor = 1.0;/' \
    "$4" >/tmp/noise.conf
exec /usr/local/bin/rtl_airband -F -e -c /tmp/noise.conf
