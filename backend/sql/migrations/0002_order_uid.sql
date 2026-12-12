-- Assign an opaque identifier to existing orders while preserving foreign keys.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM pg_attribute
        WHERE attrelid = 'orders'::regclass AND attname = 'order_id' AND NOT attisdropped
    ) THEN
        RETURN;
    END IF;

    ALTER TABLE orders ADD COLUMN IF NOT EXISTS order_uid uuid;
    ALTER TABLE orders ALTER COLUMN order_uid SET DEFAULT gen_random_uuid();
    UPDATE orders SET order_uid = gen_random_uuid() WHERE order_uid IS NULL;
    ALTER TABLE orders ALTER COLUMN order_uid SET NOT NULL;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'orders'::regclass AND conname = 'orders_order_uid_key'
    ) THEN
        ALTER TABLE orders ADD CONSTRAINT orders_order_uid_key UNIQUE (order_uid);
    END IF;
END;
$$;
