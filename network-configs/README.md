# Network Configuration Files

Config files for the free5GC core and UERANSIM v3.2.8 radio simulator used
by this testbed. Live, authoritative copies run from `~/free5gc/config/`
and `~/UERANSIM/config/` on the test server.

## Security note

USIM authentication key/OP/OPc values in the UE configs under `ueransim/`
have been redacted (replaced with `REDACTED_*` placeholders) before
publishing, as they were found to differ from free5GC's well-known public
demo values and were therefore treated as deployment-specific credentials.
To reproduce this testbed, generate your own key/OPc values and provision
matching subscriber entries in free5GC's MongoDB (see
`provisioned_supis.json` for the SUPI scheme used).

## free5gc/
The 11 network functions started by `resilient_core_start.sh`: nrf, udr,
udm, ausf, nssf, pcf, bsf, nef, upf, amf, smf.

## ueransim/
- `free5gc-gnb.yaml` -- the gNB config
- `shuttle1.yaml` .. `shuttle5.yaml` -- SUPIs imsi-208930000000101..105
- `drone1.yaml`, `drone2.yaml` -- SUPIs imsi-208930000000201/202 (active fleet)
- `drone3.yaml` -- SUPI imsi-208930000000203 (provisioned, not currently
  used in `common.py`'s UE_REGISTRY)
