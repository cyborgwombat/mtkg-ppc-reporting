{{ config(
    materialized='view',
    schema='marketing_analytics',
    alias='gads_mcc'
) }}

WITH
  base_agg AS (
    SELECT
      customer_id,
      campaign_id,
      ad_group_id,
      segments_date,

      -- aggregate core metrics
      SUM(metrics_clicks) AS m_clicks,
      SUM(
        CASE
          WHEN segments_click_type IN ('URL_CLICKS', 'PRODUCT_LISTING_AD_CLICKS')
            THEN metrics_impressions
          ELSE 0
        END
      ) AS m_impressions,
      SUM(metrics_conversions)       AS m_conversions,
      SUM(metrics_conversions_value) AS m_conversions_value,
      SUM(metrics_cost_micros)       AS m_cost_micros,
      SUM(metrics_ctr)               AS m_ctr,

      MIN(_LATEST_DATE) AS _LATEST_DATE,
      MIN(_DATA_DATE)   AS _DATA_DATE

    FROM {{ source('google_ads_mcc', 'ads_AdGroupStats_8920437219') }}
    GROUP BY customer_id, campaign_id, ad_group_id, segments_date
  ),

  crossdevice_agg AS (
    SELECT
      customer_id,
      campaign_id,
      ad_group_id,
      segments_date,

      ANY_VALUE(metrics_absolute_top_impression_percentage) AS metrics_absolute_top_impression_percentage,
      ANY_VALUE(metrics_search_absolute_top_impression_share) AS metrics_search_absolute_top_impression_share,
      ANY_VALUE(metrics_search_exact_match_impression_share) AS metrics_search_exact_match_impression_share,
      ANY_VALUE(metrics_search_impression_share) AS metrics_search_impression_share,
      ANY_VALUE(metrics_search_top_impression_share) AS metrics_search_top_impression_share
    FROM {{ source('google_ads_mcc', 'ads_AdGroupCrossDeviceStats_8920437219') }}
    GROUP BY customer_id, campaign_id, ad_group_id, segments_date
  ),

  enriched AS (
    SELECT
      b.*,
      c.metrics_absolute_top_impression_percentage,

      -- correct null or placeholder 0.0999 to 0.025
      COALESCE(
        NULLIF(c.metrics_search_absolute_top_impression_share, 0.0999),
        0.025
      ) AS metrics_search_absolute_top_impression_share,

      c.metrics_search_exact_match_impression_share,
      c.metrics_search_impression_share,
      c.metrics_search_top_impression_share,

      -- calculated fields using corrected share
      -- compute each metric off eligible impressions directly
      (
        b.m_impressions / NULLIF(c.metrics_search_impression_share, 0)
      )
      * COALESCE(NULLIF(c.metrics_search_absolute_top_impression_share, 0.0999), 0.025)
        AS calc_abs_top,

      (
        b.m_impressions / NULLIF(c.metrics_search_impression_share, 0)
      )
      * c.metrics_absolute_top_impression_percentage
        AS calc_top,

      (
        b.m_impressions / NULLIF(c.metrics_search_impression_share, 0)
      )
      * c.metrics_search_exact_match_impression_share
        AS calc_exact,

      (
        b.m_impressions / NULLIF(c.metrics_search_impression_share, 0)
      )
      * c.metrics_search_impression_share
        AS calc_imp_share,

      (
        b.m_impressions / NULLIF(c.metrics_search_impression_share, 0)
      )
      * c.metrics_search_top_impression_share
        AS calc_top_imp_share,

      -- eligible impressions formula itself
      b.m_impressions / NULLIF(c.metrics_search_impression_share, 0)
        AS calc_eligible_impr

    FROM base_agg AS b
    LEFT JOIN crossdevice_agg AS c
      USING (customer_id, campaign_id, ad_group_id, segments_date)
  ),

  campaign_dim AS (
    SELECT
      customer_id,
      campaign_id,
      ANY_VALUE(campaign_name) AS campaign_name
    FROM {{ source('google_ads_mcc', 'ads_Campaign_8920437219') }}
    GROUP BY customer_id, campaign_id
  ),

  adgroup_dim AS (
    SELECT
      customer_id,
      ad_group_id,
      ANY_VALUE(ad_group_name) AS ad_group_name
    FROM {{ source('google_ads_mcc', 'ads_AdGroup_8920437219') }}
    GROUP BY customer_id, ad_group_id
  ),

  -- Segmentation Logic Begins
  base AS (
    SELECT
      e.*,
      cd.campaign_name,
      ag.ad_group_name,

      -- Seg-T2 / Seg-T1
      SUBSTR(cd.campaign_name, 1, 3)                           AS Seg_T2,
      CASE
        WHEN REGEXP_CONTAINS(UPPER(cd.campaign_name), r'BRA') THEN 'BRA'
        WHEN REGEXP_CONTAINS(UPPER(cd.campaign_name), r'PRO') THEN 'PRO'
        WHEN REGEXP_CONTAINS(UPPER(cd.campaign_name), r'REM') THEN 'REM'
        WHEN REGEXP_CONTAINS(UPPER(cd.campaign_name), r'GEN') THEN 'REM'
        WHEN REGEXP_CONTAINS(UPPER(cd.campaign_name), r'PRM') THEN 'REM'
        ELSE 'NBR'
      END AS Seg_T1,

      -- Seg-Camp-Type
      CASE
        WHEN SUBSTR(cd.campaign_name, 1, 3) = 'DGN' THEN 'DGN'
        WHEN SUBSTR(cd.campaign_name, 1, 3) = 'DIS' THEN 'DIS'
        WHEN SUBSTR(cd.campaign_name, 1, 3) = 'SHP' THEN 'SHP'
        ELSE 'SER'
      END AS Seg_Camp_Type,

      -- Seg-COU
      CASE
        WHEN REGEXP_CONTAINS(cd.campaign_name, r'DE-DE') THEN 'DE'
        WHEN REGEXP_CONTAINS(cd.campaign_name, r'DE-AT') THEN 'AT'
        WHEN REGEXP_CONTAINS(cd.campaign_name, r'FR-FR') THEN 'FR'
        WHEN REGEXP_CONTAINS(cd.campaign_name, r'ES-ES') THEN 'ES'
        WHEN REGEXP_CONTAINS(cd.campaign_name, r'EN-GB') THEN 'GB'
        ELSE NULL
      END AS Seg_COU,

      -- Seg-is-SPZ
      CASE
        WHEN REGEXP_CONTAINS(cd.campaign_name, r'SPZ') THEN 'SPZ'
        ELSE '-'
      END AS Seg_is_SPZ,

      -- SSE-COM
      IF(
        SUBSTR(cd.campaign_name, 1, 3) = 'COM',
        SUBSTR(cd.campaign_name, 11, 3),
        '-'
      ) AS SSE_COM,

      -- Seg-List
      CASE
        WHEN REGEXP_CONTAINS(ag.ad_group_name, r'1L') THEN '1L'
        WHEN REGEXP_CONTAINS(ag.ad_group_name, r'2L') THEN '2L'
        ELSE '-'
      END AS Seg_List,

      -- Seg-Match
      CASE
        -- SER: pull the match token from the 4th+5th char, e.g. "1L_EM|..." → "EM"
        -- (Can't reference Seg_Camp_Type alias within same SELECT in BigQuery; use the prefix logic directly.)
        WHEN SUBSTR(cd.campaign_name, 1, 3) NOT IN ('DGN', 'DIS', 'SHP') THEN SUBSTR(ag.ad_group_name, 4, 2)
        -- SHP: pull the last 2 chars, e.g. "...-BM" → "BM"
        WHEN SUBSTR(cd.campaign_name, 1, 3) = 'SHP' THEN SUBSTR(ag.ad_group_name, -2)
        ELSE '-'
      END AS Seg_Match,

      -- SSE-COMGroup
      CASE
        WHEN SUBSTR(cd.campaign_name, 1, 3) = 'COM' AND SUBSTR(cd.campaign_name, 11, 3) = 'ZYN' THEN 'ZYN'
        WHEN SUBSTR(cd.campaign_name, 1, 3) = 'COM' AND SUBSTR(cd.campaign_name, 11, 3) = 'VEL' THEN 'VEL'
        WHEN SUBSTR(cd.campaign_name, 1, 3) = 'COM' AND SUBSTR(cd.campaign_name, 11, 3) IN ('KIL', 'PAB') THEN 'KIP'
        WHEN SUBSTR(cd.campaign_name, 1, 3) = 'COM' AND SUBSTR(cd.campaign_name, 11, 3) = 'NOS' THEN 'NOS'
        WHEN SUBSTR(cd.campaign_name, 1, 3) = 'COM' THEN 'Other'
        ELSE '-'
      END AS SSE_COMGroup,

      -- Seg-COM2LType
      CASE
        WHEN REGEXP_CONTAINS(ag.ad_group_name, r'STR') THEN 'STR'
        WHEN REGEXP_CONTAINS(ag.ad_group_name, r'STW') THEN 'STW'
        WHEN REGEXP_CONTAINS(ag.ad_group_name, r'ZBF') THEN 'ZBF'
        WHEN REGEXP_CONTAINS(ag.ad_group_name, r'FOR') THEN 'FOR'
        ELSE '---'
      END AS Seg_COM2LType

    FROM enriched AS e
    LEFT JOIN campaign_dim AS cd
      ON e.customer_id = cd.customer_id
     AND e.campaign_id = cd.campaign_id
    LEFT JOIN adgroup_dim AS ag
      ON e.customer_id = ag.customer_id
     AND e.ad_group_id = ag.ad_group_id
  )

SELECT
  b.*,

  -- convert micros → currency units
  ROUND(b.m_cost_micros / 1e6, 2) AS m_cost,

  -- SVI-1
  CASE
    WHEN b.Seg_T1 = 'SHP' THEN 'SHP'
    WHEN b.Seg_T2 = 'COM' THEN CONCAT('COM_', b.SSE_COMGroup)
    WHEN b.Seg_T2 = 'NBR' THEN CONCAT('NBR_', b.Seg_List)
    ELSE NULL
  END AS SVI_1,

  -- SVI-2
  CASE
    WHEN b.Seg_T1 = 'SHP' THEN SUBSTR(b.ad_group_name, -6)
    WHEN b.Seg_T2 = 'COM' THEN CONCAT('COM_', b.SSE_COMGroup, '_', b.Seg_List)
    WHEN b.Seg_T2 = 'NBR' THEN CONCAT('NBR_', b.Seg_List)
    ELSE NULL
  END AS SVI_2,

  -- date metrics based on segments_date
  FORMAT_DATE('%y-%m', b.segments_date)                        AS YY_MM,
  FORMAT_DATE('%y-%V', b.segments_date)                        AS YY_WW,
  EXTRACT(WEEK FROM b.segments_date)                           AS Week,
  EXTRACT(MONTH FROM b.segments_date)                          AS Month,
  EXTRACT(YEAR FROM b.segments_date)                           AS Year,
  EXTRACT(DAY FROM b.segments_date)                            AS MonthDay,
  EXTRACT(DAYOFWEEK FROM b.segments_date)                      AS DayOfWeek,
  b.segments_date >= DATE_SUB(CURRENT_DATE(), INTERVAL 7 DAY)  AS L07,
  b.segments_date >= DATE_SUB(CURRENT_DATE(), INTERVAL 14 DAY) AS L14,
  b.segments_date >= DATE_SUB(CURRENT_DATE(), INTERVAL 30 DAY) AS L30,
  b.segments_date >= DATE_SUB(CURRENT_DATE(), INTERVAL 90 DAY) AS L90

FROM base AS b
-- Exclude known-bad campaign naming patterns that would otherwise produce
-- NULL dimensions and confuse downstream analysis.
-- See: docs/excluded_campaigns.md
WHERE NOT REGEXP_CONTAINS(b.campaign_name, r'Sales-Display-1')

