# Data Rescue report

input rows: 16  ->  clean: 11  quarantined: 2

## Fixes applied

- date normalized: 3
- duplicate SKU merged: 3
- email normalized: 5
- price normalized: 11
- price unparseable -> left empty: 1
- stock non-numeric -> left empty: 1

## Flagged (kept, but a human should look)

- A-1005 stock='seven': not a number -> left empty
- A-1006 email='Bob[at]acme.com': not a valid address
- A-1008 price='N/A': unparseable

## Quarantined

- no SKU - cannot be keyed: {'sku': '', 'name': 'Acme Mystery Box', 'price': '20.00', 'updated': '2024-03-09', 'email': 'unknown@acme.com', 'stock': '2'}
- impossible date '2024-13-40': {'sku': 'A-1010', 'name': 'Acme Cap', 'price': '33', 'updated': '2024-13-40', 'email': 'cap@acme.com', 'stock': '5'}
