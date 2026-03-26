WITH dupes AS (
  SELECT
    customer_id,
    campaign_id,
    ad_group_id,
    segments_date,
    COUNT(*) AS row_count
  FROM `reporting-446813.marketing_analytics.gads_mcc`
  GROUP BY customer_id, campaign_id, ad_group_id, segments_date
  HAVING COUNT(*) > 1
)
SELECT COUNT(*) AS violations
FROM dupes

