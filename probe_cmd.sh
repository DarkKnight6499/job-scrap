#!/usr/bin/env bash
# temp round 2
UA="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
mkdir -p probe_out
get() { code=$(curl -s -L -m 40 -A "$UA" -H "Accept-Language: en-US,en;q=0.9" -o "probe_out/$1" -w "%{http_code} %{size_download} %{url_effective}" "$2"); echo "$1 $code" | tee -a probe_out/_index.txt; sleep 3; }
get sj.job1 https://www.selbyjennings.com/sitemap-job-1.xml
get sj.genus https://www.selbyjennings.com/sitemap-general-en-us.xml
get hs.sitemap https://www.harringtonstarr.com/api/sitemap.xml
get hs.search https://www.harringtonstarr.com/candidates/job-search/
get hb.sitemap https://www.hunterbond.com/api/sitemap.xml
get venn.js https://cdn.wearevennture.co.uk/cdn/common/js/jobs/joblistings.js
get hb.terms https://www.hunterbond.com/privacy-policy/
get ok.jobs https://oxfordknight.co.uk/crb_job-sitemap.xml
get ok.loc https://oxfordknight.co.uk/crb_job_location-sitemap.xml
get ok.wpjson https://oxfordknight.co.uk/wp-json/wp/v2/types
get ok.job https://oxfordknight.co.uk/jobs/algorithmic-trader-junior-dubai-uae-2/
get og.jobs https://www.optionsgroup.com/job-sitemap.xml
get og.find https://www.optionsgroup.com/careers/jobs-with-our-clients/find-a-job/
get og.wpjson https://www.optionsgroup.com/wp-json/wp/v2/types
get md.home https://www.madisondavis.com/
get md2.home https://madison-davis.com/
