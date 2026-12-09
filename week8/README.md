# Week 8: Give your intent a schema

Student ID suffix 3186, so NN = 86 and every address is in **10.86.0.0/16**. The full student ID is not stored here.

`intent.yaml` describes a small studio network: seven VLANs (staff, render servers, archive, guest Wi-Fi, VoIP, printers, management) and seven ACL entries between their /24s. `wic2005-intent.yang` turns the rules that used to live in the file's comments into a YANG model. `validate.py` translates the YAML into the model's JSON and asks yanglint. `sync.py` calls that gate before anything else, so an intent that breaks the model is never planned and never reaches the API.

```
week8/
├── intent.yaml               the intent (also tests/good.yaml)
├── wic2005-intent.yang       the model, revision 2 (2026-12-10)
├── validate.py               course starter; to_json() written
├── sync.py                   Week 7-style sync, with the YANG gate first
├── run_tests.sh              course runner, unchanged
├── capture_week8.sh          re-creates everything in evidence/
├── tests/                    good.yaml, good-with-log.yaml + 29 bad-*.yaml, one broken rule each
├── evidence/                 tests.txt, gate.txt, update.txt (+ extras)
├── old/                      wic2005-intent.yang revision 1; example-wifi.yang from lab Step 7
├── scratch/                  a breaking change, for the G4 check only
└── example-vlans.yang, example-wifi.yang, wifi-*.json   lab Steps 4 to 7
```

## Run it

In the `yanglab` container (`python:3.12` with `pip install pyang pyyaml requests` and `libyang3-tools`), from `week8/`:

```sh
M=/usr/local/share/yang/modules
pyang --strict wic2005-intent.yang && pyang -f tree wic2005-intent.yang
python3 validate.py intent.yaml --emit-json intent.json
sh run_tests.sh

# With Week 7's API on the apilab network (labapi.py --id 3186) and yanglab connected to it:
export LAB_USERNAME=netops LAB_PASSWORD=netops-pass
python3 sync.py intent.yaml --dry-run
sh capture_week8.sh          # writes evidence/
```

## The model (G1)

```
module: wic2005-intent
  +--rw intent
     +--rw student-id-last4    string
     +--rw vlans
     |  +--rw vlan* [id]
     |     +--rw id      vlan-id
     |     +--rw name    name
     +--rw acl
        +--rw entry* [description]
           +--rw description    string
           +--rw action         enumeration
           +--rw src            own-prefix
           +--rw dst            own-prefix
           +--rw protocol?      enumeration
           +--rw port?          inet:port-number
           +--rw log?           boolean
```

| Rule from intent.yaml | How the model enforces it |
| --- | --- |
| VLAN ids 2 to 4094 | `typedef vlan-id`: `uint16 { range "2..4094"; }` |
| each VLAN id listed once | `id` is the list key, so a second VLAN 50 is a duplicate instance |
| at least 6 VLANs | `min-elements 6` on `vlan` |
| names of 1 to 32 letters, digits, `-` or `_` | `typedef name`: `length "1..32"`, `pattern '[A-Za-z0-9_\-]+'`, and `mandatory true` |
| at least 4 ACL entries | `min-elements 4` on `entry` |
| every entry has a description, unique | `description` is the list key: it can't be missing, and two equal ones are duplicate instances |
| addresses only from 10.86.0.0/16, always with a length | `typedef own-prefix`: `inet:ipv4-prefix` (the `/length` is required) plus `pattern '10\.86\.[0-9.]+/(1[6-9]\|2[0-9]\|3[0-2])'`. The length check matters: `10.86.0.0/8` starts with 10.86 but really means 10.0.0.0/8 |
| at least one permit, one deny, one entry with a port | three `must` statements on the `acl` container: `entry[action = 'permit']`, `entry[action = 'deny']`, `entry[port]`, each with its own `error-message` |
| protocol tcp, udp, icmp or any; any if not given | `enumeration` with `default "any"` |
| a port only on tcp or udp, 1 to 65535 | `when "../protocol = 'tcp' or ../protocol = 'udp'"` on `port`, and `inet:port-number { range "1..65535"; }` |

The ACL list is `ordered-by user`, because ACL entries are evaluated top to bottom. `pyang --strict` is clean (see the top of `evidence/tests.txt`).

## The gate (G2)

`to_json()` only renames: `student_id_last4` becomes the leaf `student-id-last4`, and the two lists move inside their containers (`vlans/vlan`, `acl/entry`), as RFC 7951 encodes them. Values are copied untouched, so VLAN 4095 reaches yanglint as 4095. Unknown keys are copied too, so a typo such as `acton` is rejected by the model rather than silently dropped. A key whose value is `null` is left out, because YAML `null` means "not given".

`sync.py` calls `validate()` as its very first step. If the intent is invalid it prints yanglint's reason and exits with 1. It has not logged in, has not read the API, and has not even imported `requests`. Week 7's checks in `load_intent()` are gone; it now only reshapes an already valid intent into the API's form (protocol defaults to `any`, port to null, and the revision 2 `log` flag is not sent, because the API has no such field).

## The tests (G3)

`tests/good.yaml` is `intent.yaml`, and `tests/good-with-log.yaml` adds revision 2's optional `log` flag to one entry. There are 29 `tests/bad-*.yaml` files, each a copy of `good.yaml` with exactly one rule broken:

- VLANs: id 4095, id 1, a duplicate id, only five VLANs, a name with a space, an empty name, a 33-character name, a VLAN without a name.
- ACL entries: only three entries, no description, an empty description, a duplicate description, no action, action `allow`, no source, no destination, protocol `gre`.
- Addresses: outside the block, no prefix length, an octet of 300, a /8 that starts with 10.86.
- Whole-ACL rules: no permit, no deny, no entry with a port.
- Ports: on icmp, on an explicit `any`, with no protocol given (so `any` by default), port 0, port 65536.

- `evidence/tests.txt`: `pyang --strict`, the tree, and `sh run_tests.sh`. All 31 files behave as expected.
- `evidence/gate.txt`: `sync.py --dry-run` on `bad-vlan-4095.yaml` with credentials, then again with `env -u LAB_USERNAME -u LAB_PASSWORD`. Both stop at the model with the same yanglint message. Neither complains about a login, so neither reached the API.

## The model change (G4)

`old/wic2005-intent.yang` is revision 1 (2026-12-09). Revision 2 (2026-12-10) adds one optional leaf, `log` (boolean, default false), to ACL entries. `pyang -P $M/ietf --check-update-from old/wic2005-intent.yang wic2005-intent.yang` prints COMPATIBLE.

In `scratch/wic2005-intent.yang` I removed `enum icmp` from `protocol`. Against the same `old/` copy, pyang reports `the enum 'icmp' ... is illegally removed`. Both runs are in `evidence/update.txt`.

## Answers (G5)

**1. Which rules could you not express in YANG, or only awkwardly? Where should they live instead?**

Every rule in `intent.yaml`'s comments is enforced, but two of them only awkwardly. The address block is a regular expression on the text of the prefix, not a real "is this prefix inside 10.86.0.0/16" test. It only works because my block is a /16 that lines up with whole octets, and I had to add the length part by hand after noticing that `10.86.0.0/8` matched a plain `10\.86\.` pattern. "At least one permit, one deny, one entry with a port" is expressed with `must` and XPath, which works, but the error comes from the whole `acl` container, not from a specific entry.

The rule YANG can't sensibly express is the one in the question. `10.86.40.5/24` has host bits set. My model accepts it, because `inet:ipv4-prefix` is only a pattern and RFC 6991 just says the canonical form has host bits zeroed. The lab API rejects it with `422 src must be a network in CIDR form` because it uses Python's `ipaddress.ip_network(strict=True)` (both runs are in `evidence/host-bits.txt`). Checking host bits in YANG would mean a pattern per prefix length, or XPath string arithmetic on each octet. Both are unreadable. Checks like this belong in code that understands addresses: the server, or the controller that implements the model, which can also do checks YANG can't do at all, such as overlapping or shadowed ACL entries. The schema should keep the structural rules that every client must know, and the server should keep the semantic checks.

**2. How would one model, shared by the whole class, express "addresses from the owner's block"?**

The block can't be a constant in a shared model, so it has to come from the data. Every intent already carries `student-id-last4`, so a `must` on each address can compare the prefix with a block derived from that leaf. For example, `starts-with(., concat('10.', number(substring(/wi:intent/wi:student-id-last4, 3, 2)), '.'))`, where `number()` drops a leading zero (07 becomes 7). I tried this `must` on `src` in a scratch copy of my module: my intent still passed, and the same intent with `student-id-last4: "3187"` was rejected. A cleaner design would be an explicit `owner-block` leaf of type `inet:ipv4-prefix`, set once per owner, with the "inside the block" check done by the server, because XPath has no prefix arithmetic. Another option is one shared base module plus a small per-student module that uses `deviation` or `augment` to narrow the address type. Either way, the shared model defines the shape, and the owner-specific value lives in the data or in a deviation, not in the shared module.

**3. In Week 7's lab API, which data would be `config false` under a YANG model?**

The ACL entry `id`, which the server assigns (OpenAPI marks it `readOnly`). The whole device inventory (`/api/v1/devices`: model, `os_version`, `mgmt_ip`, site), which the network reports and nobody sets through this API. The audit log and the current token and rate-limit state (`/api/v1/lab/audit`, `X-Total-Count`, `Retry-After`). All of these describe what *is*, not what anyone *wants*.

**4. If the API validated against my model, what would its 422 tell the client that it can't now?**

Today a bad VLAN gets `{"error": "id must be a VLAN number from 1 to 4094"}`: one English sentence, for the first problem only, with no machine-readable location. Validating against the model would answer like RESTCONF's `ietf-restconf:errors` (RFC 8040). There would be an `error-path` such as `/wic2005-intent:intent/vlans/vlan[id='4095']/id`, an `error-tag` (`invalid-value`, `too-few-elements`, `data-missing`), and the model's own `error-message` ("The ACL needs at least one deny entry"). A client could highlight the exact field, handle error kinds in code instead of parsing prose, and know that the rule comes from a published schema it can check against *before* sending. Today the 422 also hides that the API's range is 1 to 4094 while my intent forbids 1. With a shared model, client and server would agree on the rules.

**5. Which change in G4 would break `sync.py`, or someone else's client, and why didn't yours?**

The scratch change, removing `enum icmp`, would break things. My own `intent.yaml` has an icmp entry (`staff-ping-printers`), so revision 1 data that was valid would be rejected, and `sync.py` would refuse to run. Any client that sends `protocol: icmp` would get errors after the server upgraded. The other changes pyang flagged while I chose one (narrowing the VLAN range to 2..1000, or adding `log` as `mandatory true`) break clients the same way: old valid data becomes invalid. My real revision 2 only *adds* an optional leaf with a default, so every revision 1 intent is still valid and means the same thing. `sync.py` reads only the fields it knows, and an old client that never sends `log` gets `false`. One caution: pyang did **not** flag giving `description` a maximum length (from `1..max` to `1..20`), which also breaks old data with longer descriptions. `--check-update-from` is a helpful check, not a proof, so the bad-file tests should be re-run against old intents after any revision.

**6. A measured value such as round-trip time: configuration or state?**

It is state. Nobody configures a round-trip time; the network measures and reports it. In YANG it is a leaf with `config false`, for example `leaf rtt-ms { type uint32; units "milliseconds"; config false; }` inside each ACL entry or target. It is shown as `+--ro` in the tree, and yanglint rejects it in `-t config` data, as lab Step 6 showed with `clients`. Under NMDA (RFC 8342) you read it from the **operational** datastore (`<operational>`), which holds configuration in use plus state. `<running>`, `<candidate>` and `<intended>` hold configuration only.

## Environment and how the evidence was made

The files in `evidence/` were generated by `capture_week8.sh` on 10 December 2026 (Malaysia time). This was an AI-operated run in a Linux cloud container, not in the course `yanglab` Docker container and not by me by hand. The container had pyang 2.7.1 (same as the course) and yanglint 2.1.30 from Ubuntu's `libyang2-tools`. The course image installs libyang3-tools (yanglint 3.12.2), so yanglint's wording may differ slightly there. Week 7's `labapi.py` (course file, unchanged) ran locally with `--id 3186`, and `LAB_API_URL` pointed at it. To reproduce in the course container, run `sh capture_week8.sh` there.
