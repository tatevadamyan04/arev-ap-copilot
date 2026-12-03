# Costs

All amounts in AMD. Figures are estimates agreed with the founder and the accountant in November 2026.

## 1. Staff cost per hour (fully loaded: salary, taxes, overhead)

| Role | Cost per hour |
|---|---|
| Accountant | 3,200 |
| Pharmacist (branch) | 3,600 |
| Founder | 18,000 |
| Courier (paper invoices, Friday run) | 2,000 |

The `effort_min` column in `ap_events.csv` is the hands-on time of the person doing that step (not the waiting time).

## 2. Early-payment discounts

These suppliers give a discount if the invoice is **paid within N calendar days of the invoice date**. The discount applies to the full invoice amount.

| Vendor | Name | Terms |
|---|---|---|
| V003 | CoolTech Service LLC | 2%/10 days |
| V005 | Paper Plus LLC | 1%/7 days |
| V007 | EcoClean Supplies LLC | 2%/10 days |
| V011 | Lusaber LLC | 1%/7 days |
| V013 | Northline Refrigeration LLC | 2%/10 days |
| V016 | Sevan Clean Service LLC | 1%/7 days |
| V019 | Veter AC Service LLC | 2%/10 days |
| V020 | Grand Paper LLC | 1%/7 days |
| V026 | Dilijan Supplies LLC | 1%/7 days |
| V027 | Krasnodar Klimat LLC | 1%/7 days |
| V029 | Aragats Security LLC | 1%/7 days |
| V030 | SmartLabel LLC | 2%/10 days |
| V031 | Erebuni Electric LLC | 1%/7 days |
| V032 | ProKholod LLC | 2%/10 days |
| V034 | Garni Pest Control LLC | 2%/10 days |
| V037 | Hrazdan Water Service LLC | 1%/7 days |

## 3. Late-payment penalties

Due date = invoice date + payment terms. These suppliers charge a penalty **per calendar day after the due date** on the invoice amount. Penalties are invoiced quarterly; some suppliers have started adding them to new invoices.

| Vendor | Name | Payment terms (days) | Penalty |
|---|---|---|---|
| V001 | Maqur Tun LLC | 30 | 0.1%/day after due |
| V002 | Vahan Security LLC | 30 | 0.1%/day after due |
| V003 | CoolTech Service LLC | 15 | 0.2%/day after due |
| V004 | Klimat Pro LLC | 15 | 0.2%/day after due |
| V009 | Frost Medical Equipment LLC | 30 | 0.1%/day after due |
| V010 | ChistoPro LLC | 30 | 0.1%/day after due |
| V013 | Northline Refrigeration LLC | 15 | 0.2%/day after due |
| V014 | Ararat Guard LLC | 30 | 0.1%/day after due |
| V017 | Kaskad Security LLC | 15 | 0.2%/day after due |
| V018 | Polar Cooling LLC | 15 | 0.1%/day after due |
| V019 | Veter AC Service LLC | 30 | 0.1%/day after due |
| V020 | Grand Paper LLC | 30 | 0.1%/day after due |
| V024 | Hayk Repairs LLC | 30 | 0.1%/day after due |
| V028 | Glass & Door Service LLC | 15 | 0.1%/day after due |
| V030 | SmartLabel LLC | 15 | 0.2%/day after due |
| V035 | ArmPack LLC | 15 | 0.2%/day after due |
| V036 | Lux Repair LLC | 15 | 0.1%/day after due |
| V037 | Hrazdan Water Service LLC | 15 | 0.2%/day after due |
| V038 | Office Pro LLC | 30 | 0.2%/day after due |
| V039 | Kotayk Clean LLC | 15 | 0.2%/day after due |
| V040 | Teplo Servis LLC | 15 | 0.2%/day after due |

All other suppliers: payment terms are 30 days (or as in `vendors.csv`), no penalty in the contract, but they complain and some reduce priority for our call-outs.

## 4. Cost of broken equipment at a branch

| Equipment | Cost per day while broken | What it includes |
|---|---|---|
| Medicine fridge | 150,000 | Cold-chain medicines that must be discarded or moved (insulin, vaccines, some antibiotics), lost sales of those items, staff time moving stock to another branch |
| Air conditioner, June–September | 60,000 | Temperature limit for stored medicines (25°C) exceeded, stock moved, lost sales, staff and customer discomfort |
| Air conditioner, October–May | 12,000 | Mostly comfort and humidity; lower stock risk |

A normal call-out (contractor comes the same or next day) means about 0.5 day of downtime.

## 5. Downtime log: urgent call-outs delayed by contractors (September–November 2026)

Recorded by the founder. "Delayed because of unpaid invoices" means the contractor said they would not come, or would come later, until older invoices were paid.

| Date | Branch | Equipment | Contractor | Days broken | Reason for delay |
|---|---|---|---|---|---|
| 2026-09-08 | B12 Nubarashen | AC | Klimat Pro (V004) | 2.0 | Contractor busy (normal) |
| 2026-09-17 | B07 Erebuni | AC | Klimat Pro (V004) | 3.0 | Unpaid invoices |
| 2026-09-26 | B09 Avan | Medicine fridge | CoolTech (V003) | 1.5 | Unpaid invoices |
| 2026-10-06 | B07 Erebuni | Medicine fridge | CoolTech (V003) | 3.0 | Unpaid invoices |
| 2026-10-19 | B03 Davtashen | Medicine fridge | CoolTech (V003) | 2.5 | Unpaid invoices (founder abroad) |
| 2026-10-22 | B12 Nubarashen | AC | Klimat Pro (V004) | 4.0 | Unpaid invoices, prepayment demanded |
| 2026-11-04 | B05 Malatia | Medicine fridge | Northline (V013) | 0.5 | Normal |
| 2026-11-12 | B09 Avan | Medicine fridge | CoolTech (V003) | 2.0 | Unpaid invoices |
| 2026-11-25 | B07 Erebuni | AC | Klimat Pro (V004) | 3.5 | Unpaid invoices, prepayment demanded |

## 6. OCR software quote (for comparison)

Setup 180,000 AMD, then 60,000 AMD per month. The vendor promises "data entry time reduced by 80%".
