#!/usr/bin/env bash
# temp round 4
UA="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
mkdir -p probe_out
get() { code=$(curl -s -L -m 40 -A "$UA" -H "Accept-Language: en-US,en;q=0.9" -o "probe_out/$1" -w "%{http_code} %{size_download} %{url_effective}" "$2"); echo "$1 $code" | tee -a probe_out/_index.txt; sleep 3; }
get md.rss "https://careers.madisondavis.com/rss/rss.smpl?ff=1&field1=&POST_EMPLOYMENT_TYPE=&field2=&field3=&field4=&field5=&field6=&keywords=&state=&api=&zip=&view=1&order=&SAVED_SEARCH_ID=&location=&category="
get md.sitemap https://careers.madisondavis.com/sitemap/104406/sitemap.xml
get sj.job2 https://www.selbyjennings.com/sitemap-job-2.xml
