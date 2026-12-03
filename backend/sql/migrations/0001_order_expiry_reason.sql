-- Preserve historical orders and allow retrying this migration.
DO $$
BEGIN
    ALTER TABLE orders ADD COLUMN IF NOT EXISTS expiry_reason text;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'orders'::regclass AND conname = 'orders_expiry_reason_check'
    ) THEN
        ALTER TABLE orders ADD CONSTRAINT orders_expiry_reason_check CHECK (
            expiry_reason IS NULL OR (
                status = '已失效'
                AND expiry_reason IN (
                    'ACCOUNT_FROZEN', 'SECURITY_DISABLED', 'NO_DAILY_PRICE',
                    'PRICE_NOT_MET', 'SETTLEMENT_ERROR'
                )
            )
        );
    END IF;
END;
$$;
