#!/usr/bin/env bash
# temp round 3
UA="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
mkdir -p probe_out
get() { code=$(curl -s -L -m 40 -A "$UA" -H "Accept-Language: en-US,en;q=0.9" -o "probe_out/$1" -w "%{http_code} %{size_download} %{url_effective}" "$2"); echo "$1 $code" | tee -a probe_out/_index.txt; sleep 3; }
get hs.terms https://www.harringtonstarr.com/terms-and-conditions/
get hs.p2 "https://www.harringtonstarr.com/candidates/job-search/?page=2"
get hs.p15 "https://www.harringtonstarr.com/candidates/job-search/?page=15"
get hs.job https://www.harringtonstarr.com/candidates/job/etf-trader-959/
get hb.search "https://www.hunterbond.com/job-search/?page=1"
get hb.job https://www.hunterbond.com/job/principal-consultant/
get hb.terms https://www.hunterbond.com/terms-and-conditions/
get md.robots https://careers.madisondavis.com/robots.txt
get md.careers https://careers.madisondavis.com/
get md.cat "https://careers.madisondavis.com/?category=C100277"
get md.terms https://madisondavis.com/terms-of-use/
get ok.terms https://oxfordknight.co.uk/terms-and-conditions/
get ok.privacy https://oxfordknight.co.uk/privacy-policy/
