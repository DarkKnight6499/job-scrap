#!/usr/bin/env bash
# temp: save what each candidate source serves publicly (robots, listing, sitemap, one job page). Removed before the PR.
UA="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
mkdir -p probe_out
get() { # name url
  code=$(curl -s -L -m 40 -A "$UA" -H "Accept-Language: en-US,en;q=0.9" -o "probe_out/$1" -w "%{http_code} %{size_download} %{url_effective}" "$2")
  echo "$1 $code" | tee -a probe_out/_index.txt; sleep 2
}
for h in jobs.garp.org jobs.prmia.org; do n=${h%.org}; n=${n#jobs.}
  get "$n.robots" "https://$h/robots.txt"
  get "$n.home" "https://$h/"
  get "$n.terms" "https://$h/terms-and-conditions"
  get "$n.mr" "https://$h/jobs/?keywords=market+risk&location=United+States&max=100&vnet=0&long=1"
  get "$n.all" "https://$h/jobs/?location=United+States&max=100&vnet=0&long=1"
  get "$n.sitemap" "https://$h/sitemap.xml"
done
get sj.robots https://www.selbyjennings.com/robots.txt
get sj.sitemap https://www.selbyjennings.com/sitemap.xml
get sj.list https://www.selbyjennings.com/en-us/jobs/f-market-risk/ls-new-york
get sj.listus https://www.selbyjennings.com/en-us/jobs/s-risk-management
get sj.job https://www.selbyjennings.com/job/vp-liquidity-risk-pr619209_1794957737
for h in www.madison-davis.com www.harringtonstarr.com www.hunterbond.com www.oxfordknight.co.uk www.analyticrecruiting.com www.optionsgroup.com; do
  get "$h.robots" "https://$h/robots.txt"; get "$h.home" "https://$h/"; get "$h.jobs" "https://$h/jobs/"; get "$h.sitemap" "https://$h/sitemap.xml"
done
