#!/usr/bin/env python3
"""Boundary and flood-membership checks; does not build a network."""
import copy
from build_overlay import load, check_mtu, check_spec, all_commands, tenant_commands
s=load('overlay.yaml')
assert check_spec(s)==[]
assert check_mtu(s)==[]
assert len(check_mtu(load('blackhole.yaml')))==2
assert check_mtu(load('mtu_a.yaml'))==[]
assert check_mtu(load('mtu_b.yaml'))==[]
b=copy.deepcopy(s); b['tenants'][0]['mtu']=1451
assert len(check_mtu(b))==1 and 'by 1 bytes' in check_mtu(b)[0]
commands=all_commands(s)
for hv,cmds in commands.items():
 for tenant in s['tenants']:
  members={where for _,where in tenant['vms']}
  selected=tenant_commands(s,hv,tenant)
  if hv not in members:
   assert selected==[]
  else:
   assert len([c for c in selected if c.startswith('bridge fdb append')])==len(members)-1
   assert not any(' remote ' in c for c in selected)
   for vm,where in tenant['vms']:
    if where==hv:
     assert any(' master br'+str(tenant['vni']) in c and '-eth' in c for c in selected)
print('PASS: MTU boundary, both fixes, rejected black hole, flood membership, no fixed remote.')
