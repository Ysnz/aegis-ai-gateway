INSERT INTO tenants VALUES ('demo', 5), ('other', 5);

INSERT INTO invoices (id, tenant, customer, customer_email, currency, total) VALUES
    ('INV-1001', 'demo', 'Northwind Ltd', 'billing@northwind.example', 'EUR', 1290.00),
    ('INV-1002', 'demo', 'Contoso SpA', 'accounts@contoso.example', 'EUR', 480.00),
    ('INV-2001', 'other', 'Fabrikam Inc', 'ap@fabrikam.example', 'USD', 75.00);

-- INV-1001 is wrong on purpose: its lines add up to 1200.00.
INSERT INTO invoice_lines (tenant, invoice_id, description, quantity, unit_price) VALUES
    ('demo', 'INV-1001', 'Consulting hours', 10, 90.00),
    ('demo', 'INV-1001', 'Support plan', 1, 300.00),
    ('demo', 'INV-1002', 'Licences', 4, 120.00),
    ('other', 'INV-2001', 'Hosting', 3, 25.00);
