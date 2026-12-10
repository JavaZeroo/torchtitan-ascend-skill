#!/usr/bin/env bash
set -euo pipefail

cd /packages
sha256sum -c SHA256SUMS
while read -r digest package; do
    cd /root
    bash "/packages/$package" --install --quiet --install-path=/opt/cann-weekly
done < /packages/SHA256SUMS
test -r /opt/cann-weekly/cann/set_env.sh
