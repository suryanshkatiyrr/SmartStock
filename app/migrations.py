import sqlite3

from flask import Flask


def migrate_sqlite_schema_if_needed(app: Flask) -> None:
    """
    Non-destructively upgrade an existing single-tenant SQLite database to per-user isolation.
    Preserves all existing real user records and associates orphaned rows with the earliest user.
    """
    uri = app.config.get("SQLALCHEMY_DATABASE_URI", "")
    if not uri.startswith("sqlite:///") or uri == "sqlite:///:memory:":
        return

    db_path = uri.replace("sqlite:///", "", 1)
    conn = sqlite3.connect(db_path)
    try:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if not tables or "products" not in tables:
            return

        def cols(table_name: str) -> set[str]:
            return {r[1] for r in conn.execute(f"PRAGMA table_info({table_name})").fetchall()}

        # Databases already managed by Alembic or Phase 3+ schema must never be rebuilt by legacy migration
        if "alembic_version" in tables or "organization_id" in cols("products"):
            return

        needs_migration = (
            "user_id" not in cols("store_settings")
            or "user_id" not in cols("categories")
            or "user_id" not in cols("products")
            or "user_id" not in cols("customers")
        )

        # Also check if products/categories/sales still have old global single-column unique autoindexes
        if not needs_migration:
            for tbl in ("categories", "products", "sales"):
                idxs = conn.execute(f"PRAGMA index_list({tbl})").fetchall()
                for idx in idxs:
                    idx_name = idx[1]
                    is_unique = bool(idx[2])
                    if is_unique and idx_name.startswith("sqlite_autoindex_"):
                        info = conn.execute(f"PRAGMA index_info('{idx_name}')").fetchall()
                        if len(info) == 1:
                            needs_migration = True
                            break

        if not needs_migration:
            # Check incremental columns added in later versions
            if "stock_movements" in tables and "purchase_id" not in cols("stock_movements"):
                needs_migration = True
            elif "store_settings" in tables and (
                "enable_low_stock_alerts" not in cols("store_settings")
                or "enable_out_of_stock_alerts" not in cols("store_settings")
            ):
                needs_migration = True

        if not needs_migration:
            return

        owner_row = conn.execute("SELECT id FROM users ORDER BY id ASC LIMIT 1").fetchone()
        default_owner_id = owner_row[0] if owner_row else None

        # If there are no users at all and no data, let SQLAlchemy rebuild cleanly; otherwise preserve data
        if default_owner_id is None:
            has_any_rows = any(
                conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] > 0
                for t in ("store_settings", "categories", "products", "customers", "sales")
                if t in tables
            )
            if not has_any_rows:
                conn.execute("PRAGMA foreign_keys=OFF")
                for t in ("stock_movements", "sale_items", "sales", "customers", "products", "categories", "store_settings"):
                    if t in tables:
                        conn.execute(f"DROP TABLE {t}")
                conn.commit()
                conn.execute("PRAGMA foreign_keys=ON")
                return

        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("BEGIN IMMEDIATE")

        # 1. store_settings
        if "store_settings" in tables:
            has_uid = "user_id" in cols("store_settings")
            conn.execute(
                """
                CREATE TABLE store_settings_new (
                    id INTEGER PRIMARY KEY,
                    user_id INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
                    business_name VARCHAR(150) NOT NULL,
                    business_tagline VARCHAR(200) NOT NULL,
                    business_email VARCHAR(120) NOT NULL,
                    business_phone VARCHAR(40) NOT NULL,
                    business_address TEXT NOT NULL,
                    tax_id VARCHAR(64) NOT NULL,
                    currency_symbol VARCHAR(8) NOT NULL,
                    default_tax_rate NUMERIC(5, 2) NOT NULL,
                    default_min_stock INTEGER NOT NULL,
                    invoice_footer TEXT NOT NULL,
                    updated_at DATETIME NOT NULL
                )
                """
            )
            uid_expr = "COALESCE(user_id, ?)" if has_uid else "?"
            conn.execute(
                f"""
                INSERT INTO store_settings_new
                (id, user_id, business_name, business_tagline, business_email, business_phone,
                 business_address, tax_id, currency_symbol, default_tax_rate, default_min_stock,
                 invoice_footer, updated_at)
                SELECT id, {uid_expr}, business_name, business_tagline, business_email, business_phone,
                       business_address, tax_id, currency_symbol, default_tax_rate, default_min_stock,
                       invoice_footer, updated_at
                FROM store_settings
                GROUP BY {uid_expr}
                """,
                (default_owner_id, default_owner_id),
            )
            conn.execute("DROP TABLE store_settings")
            conn.execute("ALTER TABLE store_settings_new RENAME TO store_settings")
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ix_store_settings_user_id ON store_settings(user_id)")

        # 2. categories
        if "categories" in tables:
            has_uid = "user_id" in cols("categories")
            conn.execute(
                """
                CREATE TABLE categories_new (
                    id INTEGER PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    name VARCHAR(80) NOT NULL,
                    description TEXT,
                    color VARCHAR(20) NOT NULL,
                    created_at DATETIME NOT NULL,
                    updated_at DATETIME NOT NULL,
                    CONSTRAINT uq_category_user_name UNIQUE (user_id, name)
                )
                """
            )
            uid_expr = "COALESCE(user_id, ?)" if has_uid else "?"
            conn.execute(
                f"""
                INSERT INTO categories_new (id, user_id, name, description, color, created_at, updated_at)
                SELECT id, {uid_expr}, name, description, color, created_at, updated_at FROM categories
                """,
                (default_owner_id,),
            )
            conn.execute("DROP TABLE categories")
            conn.execute("ALTER TABLE categories_new RENAME TO categories")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_categories_user_id ON categories(user_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_categories_name ON categories(name)")

        # 3. products
        if "products" in tables:
            has_uid = "user_id" in cols("products")
            conn.execute(
                """
                CREATE TABLE products_new (
                    id INTEGER PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    sku VARCHAR(50) NOT NULL,
                    name VARCHAR(150) NOT NULL,
                    category_id INTEGER NOT NULL REFERENCES categories(id),
                    purchase_price NUMERIC(12, 2) NOT NULL,
                    selling_price NUMERIC(12, 2) NOT NULL,
                    quantity INTEGER NOT NULL,
                    min_stock_level INTEGER NOT NULL,
                    description TEXT,
                    is_active BOOLEAN NOT NULL,
                    created_at DATETIME NOT NULL,
                    updated_at DATETIME NOT NULL,
                    CONSTRAINT uq_product_user_sku UNIQUE (user_id, sku),
                    CONSTRAINT ck_product_purchase_price_nonneg CHECK (purchase_price >= 0),
                    CONSTRAINT ck_product_selling_price_nonneg CHECK (selling_price >= 0),
                    CONSTRAINT ck_product_quantity_nonneg CHECK (quantity >= 0),
                    CONSTRAINT ck_product_min_stock_nonneg CHECK (min_stock_level >= 0)
                )
                """
            )
            uid_expr = "COALESCE(user_id, ?)" if has_uid else "?"
            conn.execute(
                f"""
                INSERT INTO products_new
                (id, user_id, sku, name, category_id, purchase_price, selling_price, quantity,
                 min_stock_level, description, is_active, created_at, updated_at)
                SELECT id, {uid_expr}, sku, name, category_id, purchase_price, selling_price, quantity,
                       min_stock_level, description, is_active, created_at, updated_at
                FROM products
                """,
                (default_owner_id,),
            )
            conn.execute("DROP TABLE products")
            conn.execute("ALTER TABLE products_new RENAME TO products")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_products_user_id ON products(user_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_products_sku ON products(sku)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_products_name ON products(name)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_products_category_id ON products(category_id)")

        # 4. customers
        if "customers" in tables:
            has_uid = "user_id" in cols("customers")
            conn.execute(
                """
                CREATE TABLE customers_new (
                    id INTEGER PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    name VARCHAR(120) NOT NULL,
                    phone VARCHAR(40) NOT NULL,
                    email VARCHAR(120),
                    address TEXT,
                    notes TEXT,
                    created_at DATETIME NOT NULL,
                    updated_at DATETIME NOT NULL
                )
                """
            )
            uid_expr = "COALESCE(user_id, ?)" if has_uid else "?"
            conn.execute(
                f"""
                INSERT INTO customers_new (id, user_id, name, phone, email, address, notes, created_at, updated_at)
                SELECT id, {uid_expr}, name, phone, email, address, notes, created_at, updated_at FROM customers
                """,
                (default_owner_id,),
            )
            conn.execute("DROP TABLE customers")
            conn.execute("ALTER TABLE customers_new RENAME TO customers")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_customers_user_id ON customers(user_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_customers_name ON customers(name)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_customers_phone ON customers(phone)")

        # 5. sales (replace global UNIQUE(invoice_number) with UNIQUE(user_id, invoice_number))
        if "sales" in tables:
            conn.execute(
                """
                CREATE TABLE sales_new (
                    id INTEGER PRIMARY KEY,
                    invoice_number VARCHAR(40) NOT NULL,
                    customer_id INTEGER REFERENCES customers(id) ON DELETE SET NULL,
                    customer_name_snapshot VARCHAR(120) NOT NULL,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    subtotal NUMERIC(12, 2) NOT NULL,
                    discount_type VARCHAR(16) NOT NULL,
                    discount_value NUMERIC(12, 2) NOT NULL,
                    discount_amount NUMERIC(12, 2) NOT NULL,
                    tax_amount NUMERIC(12, 2) NOT NULL,
                    total_amount NUMERIC(12, 2) NOT NULL,
                    payment_method VARCHAR(32) NOT NULL,
                    payment_status VARCHAR(24) NOT NULL,
                    notes TEXT,
                    sale_date DATETIME NOT NULL,
                    created_at DATETIME NOT NULL,
                    CONSTRAINT uq_sale_user_invoice UNIQUE (user_id, invoice_number),
                    CONSTRAINT ck_sale_subtotal_nonneg CHECK (subtotal >= 0),
                    CONSTRAINT ck_sale_discount_nonneg CHECK (discount_amount >= 0),
                    CONSTRAINT ck_sale_total_nonneg CHECK (total_amount >= 0)
                )
                """
            )
            conn.execute(
                """
                INSERT INTO sales_new
                (id, invoice_number, customer_id, customer_name_snapshot, user_id, subtotal,
                 discount_type, discount_value, discount_amount, tax_amount, total_amount,
                 payment_method, payment_status, notes, sale_date, created_at)
                SELECT id, invoice_number, customer_id, customer_name_snapshot,
                       COALESCE(user_id, ?), subtotal, discount_type, discount_value,
                       discount_amount, tax_amount, total_amount, payment_method,
                       payment_status, notes, sale_date, created_at
                FROM sales
                """,
                (default_owner_id,),
            )
            conn.execute("DROP TABLE sales")
            conn.execute("ALTER TABLE sales_new RENAME TO sales")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_invoice_number ON sales(invoice_number)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_customer_id ON sales(customer_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_user_id ON sales(user_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_sale_date ON sales(sale_date)")

        # 6. stock_movements (ensure user_id is populated & add purchase_id if missing)
        if "stock_movements" in tables:
            sm_cols = cols("stock_movements")
            if default_owner_id is not None:
                conn.execute(
                    "UPDATE stock_movements SET user_id = ? WHERE user_id IS NULL",
                    (default_owner_id,),
                )
            if "purchase_id" not in sm_cols:
                conn.execute(
                    "ALTER TABLE stock_movements ADD COLUMN purchase_id INTEGER REFERENCES purchases(id) ON DELETE SET NULL"
                )

        # 7. store_settings alert configuration columns
        if "store_settings" in tables:
            ss_cols = cols("store_settings")
            if "enable_low_stock_alerts" not in ss_cols:
                conn.execute(
                    "ALTER TABLE store_settings ADD COLUMN enable_low_stock_alerts BOOLEAN NOT NULL DEFAULT 1"
                )
            if "enable_out_of_stock_alerts" not in ss_cols:
                conn.execute(
                    "ALTER TABLE store_settings ADD COLUMN enable_out_of_stock_alerts BOOLEAN NOT NULL DEFAULT 1"
                )

        conn.commit()
        conn.execute("PRAGMA foreign_keys=ON")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
