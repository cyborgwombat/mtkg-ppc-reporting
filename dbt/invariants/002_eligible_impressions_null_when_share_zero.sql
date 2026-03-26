SELECT
  COUNTIF(
    metrics_search_impression_share = 0
    AND calc_eligible_impr IS NOT NULL
  ) AS violations
FROM `reporting-446813.marketing_analytics.gads_mcc`

