-- Replace the serial transaction keys in one transaction. The old trade-to-order
-- link is used to copy the existing order UUID before either serial key is dropped.
DO $migration$
BEGIN
    PERFORM set_config('lock_timeout', '10s', true);
    LOCK TABLE orders, trade IN ACCESS EXCLUSIVE MODE;

    IF NOT EXISTS (
        SELECT FROM pg_attribute
        WHERE attrelid = 'orders'::regclass AND attname = 'order_id' AND NOT attisdropped
    ) THEN
        RETURN;
    END IF;

    ALTER TABLE orders ADD COLUMN IF NOT EXISTS order_uid uuid;
    ALTER TABLE orders ALTER COLUMN order_uid SET DEFAULT gen_random_uuid();
    UPDATE orders SET order_uid = gen_random_uuid() WHERE order_uid IS NULL;

    ALTER TABLE trade ADD COLUMN trade_uid uuid, ADD COLUMN order_uid uuid;
    UPDATE trade t
    SET trade_uid = gen_random_uuid(), order_uid = o.order_uid
    FROM orders o WHERE o.order_id = t.order_id;

    -- Install the UUID constraints before releasing either table to writers.
    ALTER TABLE trade
        DROP COLUMN trade_id,
        DROP COLUMN order_id,
        ALTER COLUMN trade_uid SET DEFAULT gen_random_uuid(),
        ALTER COLUMN order_uid SET NOT NULL,
        ADD PRIMARY KEY (trade_uid),
        ADD UNIQUE (order_uid);
    ALTER TABLE orders
        DROP COLUMN order_id,
        DROP CONSTRAINT IF EXISTS orders_order_uid_key,
        ADD PRIMARY KEY (order_uid);
    ALTER TABLE trade ADD FOREIGN KEY (order_uid) REFERENCES orders (order_uid)
        ON DELETE RESTRICT ON UPDATE CASCADE;

    CREATE OR REPLACE FUNCTION trg_trade_profit_check() RETURNS trigger AS $function$
    DECLARE
        v_side varchar(2);
    BEGIN
        SELECT side INTO v_side FROM orders WHERE order_uid = NEW.order_uid;
        IF v_side = '買' AND NEW.realized_profit IS NOT NULL THEN
            RAISE EXCEPTION 'realized_profit must be NULL for a buy (order_uid=%)', NEW.order_uid
                USING ERRCODE = 'check_violation';
        ELSIF v_side = '賣' AND NEW.realized_profit IS NULL THEN
            RAISE EXCEPTION 'realized_profit is required for a sell (order_uid=%)', NEW.order_uid
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END;
    $function$ LANGUAGE plpgsql;

    DROP TRIGGER IF EXISTS trade_profit_check ON trade;
    CREATE TRIGGER trade_profit_check BEFORE INSERT OR UPDATE ON trade
        FOR EACH ROW EXECUTE FUNCTION trg_trade_profit_check();
END;
$migration$;
