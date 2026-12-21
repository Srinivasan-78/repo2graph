# Repo map: terraform-aws-vpc

files: 111  nodes: 2076  edges: 4857
languages: hcl=77, md=24, yml=4, yaml=2, json=1

## Most depended-on files
- modules/flow-log/main.tf (in=2)
- modules/vpc-endpoints/main.tf (in=2)

## Most called symbols
- examples/block-public-access/main.tf::module.vpc (module, in=108)
- examples/complete/main.tf::module.vpc (module, in=108)
- examples/ipam/main.tf::module.vpc_ipam_set_netmask (module, in=103)
- examples/ipv6-dualstack/main.tf::module.vpc (module, in=103)
- examples/ipv6-only/main.tf::module.vpc (module, in=103)
- examples/manage-default-vpc/main.tf::module.vpc (module, in=103)
- examples/network-acls/main.tf::module.vpc (module, in=103)
- examples/outpost/main.tf::module.vpc (module, in=103)
- examples/secondary-cidr-blocks/main.tf::module.vpc (module, in=103)
- examples/separate-route-tables/main.tf::module.vpc (module, in=103)
- examples/simple/main.tf::module.vpc (module, in=103)
- variables.tf::var.region (variable, in=77)
- variables.tf::var.tags (variable, in=40)
- variables.tf::var.name (variable, in=35)
- main.tf::local.vpc_id (local, in=28)
- main.tf::local.create_vpc (local, in=26)
- main.tf::aws_vpc.this (resource, in=25)
- examples/flow-log/main.tf::local.name (local, in=14)
- examples/flow-log/main.tf::local.tags (local, in=14)
- variables.tf::var.azs (variable, in=14)
- variables.tf::var.enable_ipv6 (variable, in=14)
- variables.tf::var.single_nat_gateway (variable, in=13)
- main.tf::aws_route_table.private (resource, in=11)
- main.tf::local.create_public_subnets (local, in=10)
- main.tf::aws_subnet.redshift (resource, in=10)