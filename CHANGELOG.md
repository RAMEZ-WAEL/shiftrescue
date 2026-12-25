# Changelog

## 19.0.3.0.2

### Fixed

- One overdue order stopped the whole comparison with "Invalid deadline". Overdue orders are common after an outage, so the page failed exactly when it was needed. They are now planned like the others, and their delay counts from the original deadline.
- A deadline that contains seconds was refused as well. Odoo copies such deadlines from sales orders. They are rounded down to the minute, never up.
- The timeline draws a due line only for deadlines inside the planning window.

### Documentation

- The README shows a recording of the whole recovery.

## 19.0.3.0.1

A maintenance release. The scheduling engine, the data model and the stored records are the same as in 19.0.3.0.0.

### Fixed

- The next trade-off could name a negative saving, such as "save -795 late minutes". That happened when a larger limit gave fewer late orders but more delay in total. The text now says that the plan adds delay.
- The same text said "from 2 to 2" when only the delay got shorter. It now says that the number of late orders stays the same.
- One minute is no longer called "1 late minutes". The Arabic texts have the same corrections.

### Changed

- `make verify` adapts to the machine. It runs one check at a time below 8 CPUs, two below 12 and three from there on. Before, it always ran three and asked Docker for four CPUs, which Docker refuses on a smaller machine.
- `taskset -c 0,1 make verify` keeps the containers on those CPUs as well.
- The database container has a memory limit of 1 GB.
- A command that waits for another one on the same stack gives up after an hour.

### Documentation

- The README explains that there are no customer priorities, VIP weights or delay limits per order.

## 19.0.3.0.0

- Up to 250 operations with OR-Tools CP-SAT. A second search confirms every proof.
- Several stops, maintenance, material shortages, started work and what-if working time.
- Database triggers protect an apply against bookings made at the same time.
- Station load, orders at risk, root causes and an Arabic interface.
- At the largest compared limit the page says that a larger one was not tried.

## 19.0.2.0.0

- First release for native Odoo 19 records: compare, approve and apply for up to 32 operations.
