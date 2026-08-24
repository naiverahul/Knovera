-- Wipe Stockflow business data, keep users + login/2FA.
--
-- KEEPS: auth_user, auth_group, auth_permission, M2M join tables,
--        core_useraccess, core_twofactordevice, core_recoverycode,
--        core_trusteddevice, core_usersession
--        django_migrations, django_content_type (never touch)
--
-- WIPES: parties, products, bills, purchases, stock, vouchers, masters…
--
-- Run on ECS (local Postgres):
--   pg_dump -h 127.0.0.1 -U stockflow stockflow > ~/stockflow-before-wipe.sql
--   psql -h 127.0.0.1 -U stockflow -d stockflow -f scripts/wipe_business_data.sql
--
-- Optional: also clear browser login cookies (users stay, everyone re-logs in):
--   TRUNCATE django_session RESTART IDENTITY;

BEGIN;

TRUNCATE TABLE
    core_billline,
    core_billchargeline,
    core_billformatasset,
    core_bill,
    core_dispatchline,
    core_dispatch,
    core_partyvoucherbilladjust,
    core_partyvoucherline,
    core_partyvoucher,
    core_purchaseline,
    core_purchasechargeline,
    core_purchase,
    core_rawmaterialprice,
    core_weighline,
    core_entrybatch,
    core_stockledger,
    core_bookingline,
    core_booking,
    core_bomline,
    core_productratevalue,
    core_rateformula,
    core_ratevariable,
    core_ratecardentry,
    core_product,
    core_productcategory,
    core_party,
    core_einvoicelog,
    core_appnotification,
    core_backuprun,
    core_bankaccount,
    core_billformat,
    core_purchaseaccount,
    core_purchasechargeaccount,
    core_companyprofile,
    core_unit,
    django_admin_log
RESTART IDENTITY CASCADE;

COMMIT;

-- Sanity check (run separately):
--   SELECT 'users' AS what, count(*) FROM auth_user
--   UNION ALL SELECT 'parties', count(*) FROM core_party
--   UNION ALL SELECT 'bills', count(*) FROM core_bill
--   UNION ALL SELECT '2fa devices', count(*) FROM core_twofactordevice;
