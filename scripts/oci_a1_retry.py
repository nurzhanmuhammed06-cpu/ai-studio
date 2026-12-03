"""Keep trying to create the Always Free Ampere A1 VM until Oracle has capacity.

Oracle often answers "Out of host capacity" for free A1 shapes. Free capacity appears for minutes
at a time, so this script retries every few minutes across all availability domains.

Safety: it only ever creates VM.Standard.A1.Flex within the Always Free limits (4 OCPU / 24 GB in total
across all A1 instances, 200 GB of boot volumes). It refuses to run if the request would exceed them,
and it stops as soon as one instance exists.

Setup (once, on the machine that runs it):
    pip install oci httpx
    Oracle console → profile → My profile → API keys → Add API key → download the private key,
    then save the "Configuration file preview" as ~/.oci/config with key_file pointing to that key.
    An SSH key pair for the VM: ~/.ssh/oracle_steinway(.pub)  (ssh-keygen -t ed25519 -f ~/.ssh/oracle_steinway)

Run:
    python scripts/oci_a1_retry.py --ocpus 4 --memory 24
On the Wayne server it runs 24/7 in Docker instead (see deploy/ORACLE.md, profile "a1"):
    sudo docker compose --profile a1 up -d a1hunter
Optional: --env path/to/.env sends a Telegram message (TELEGRAM_BOT_TOKEN, OWNER_TELEGRAM_IDS) on success.
"""
from __future__ import annotations

import argparse
import os
import random
import sys
import time
from pathlib import Path

SHAPE = "VM.Standard.A1.Flex"
FREE_OCPUS, FREE_MEM_GB, FREE_BOOT_GB = 4, 24, 200
DEFAULT_NAME = "wayne-a1"  # not "wayne": that is the name of the small server Wayne runs on now


def log(msg: str) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def read_env(path: Path) -> dict[str, str]:
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def telegram(env: dict[str, str], text: str) -> None:
    """Message every owner. Reads TELEGRAM_BOT_TOKEN / OWNER_TELEGRAM_IDS from --env or the environment."""
    token = env.get("TELEGRAM_BOT_TOKEN") or os.environ.get("TELEGRAM_BOT_TOKEN")
    owners = [o.strip() for o in (env.get("OWNER_TELEGRAM_IDS") or os.environ.get("OWNER_TELEGRAM_IDS") or "").split(",")
              if o.strip()]
    if not token or not owners:
        log("telegram: no TELEGRAM_BOT_TOKEN / OWNER_TELEGRAM_IDS, message not sent")
        return
    import httpx
    for owner in owners:
        for _ in range(5):  # the success message must not be lost to one network hiccup
            try:
                r = httpx.post(f"https://api.telegram.org/bot{token}/sendMessage",
                               data={"chat_id": owner, "text": text}, timeout=20)
                if r.status_code == 200:
                    break
                log(f"telegram notify: HTTP {r.status_code}")
            except Exception as e:  # noqa: BLE001 — notification is best effort
                log(f"telegram notify failed: {type(e).__name__}")
            time.sleep(10)


def ensure_network(vn, oci, compartment: str) -> str:
    """Find or create a VCN with an internet gateway and a public subnet. Returns the subnet id."""
    models = oci.core.models
    vcns = [v for v in vn.list_vcns(compartment_id=compartment).data if v.lifecycle_state == "AVAILABLE"]
    vcn = next((v for v in vcns if v.display_name == f"wayne-vcn"), None) or (vcns[0] if vcns else None)
    if vcn is None:
        log("creating VCN 10.0.0.0/16")
        vcn = vn.create_vcn(models.CreateVcnDetails(compartment_id=compartment, cidr_blocks=["10.0.0.0/16"],
                                                    display_name=f"wayne-vcn", dns_label="wayne")).data
        vcn = oci.wait_until(vn, vn.get_vcn(vcn.id), "lifecycle_state", "AVAILABLE").data
    subnets = [s for s in vn.list_subnets(compartment_id=compartment, vcn_id=vcn.id).data
               if s.lifecycle_state == "AVAILABLE" and not s.prohibit_public_ip_on_vnic]
    if subnets:
        return subnets[0].id
    igws = vn.list_internet_gateways(compartment_id=compartment, vcn_id=vcn.id).data
    igw = igws[0] if igws else vn.create_internet_gateway(models.CreateInternetGatewayDetails(
        compartment_id=compartment, vcn_id=vcn.id, is_enabled=True, display_name=f"wayne-igw")).data
    rt = vn.get_route_table(vcn.default_route_table_id).data
    if not any(r.destination == "0.0.0.0/0" for r in rt.route_rules):
        vn.update_route_table(rt.id, models.UpdateRouteTableDetails(route_rules=[*rt.route_rules, models.RouteRule(
            destination="0.0.0.0/0", destination_type="CIDR_BLOCK", network_entity_id=igw.id)]))
    log("creating public subnet 10.0.0.0/24")
    sub = vn.create_subnet(models.CreateSubnetDetails(
        compartment_id=compartment, vcn_id=vcn.id, cidr_block="10.0.0.0/24", display_name=f"wayne-public",
        dns_label="pub", prohibit_public_ip_on_vnic=False)).data
    return oci.wait_until(vn, vn.get_subnet(sub.id), "lifecycle_state", "AVAILABLE").data.id


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ocpus", type=float, default=4)
    ap.add_argument("--memory", type=float, default=24)
    ap.add_argument("--name", default=DEFAULT_NAME)
    ap.add_argument("--boot-gb", type=int, default=50)
    ap.add_argument("--interval", type=int, default=150, help="seconds between rounds (± jitter)")
    ap.add_argument("--config", default="~/.oci/config")
    ap.add_argument("--ssh-key", default="~/.ssh/oracle_steinway.pub")
    ap.add_argument("--env", default="")
    args = ap.parse_args()

    import oci  # imported here so --help works without the SDK

    config = oci.config.from_file(str(Path(args.config).expanduser()))
    compartment = config["tenancy"]
    identity = oci.identity.IdentityClient(config)
    compute = oci.core.ComputeClient(config)
    vn = oci.core.VirtualNetworkClient(config)
    env = read_env(Path(args.env)) if args.env else {}
    ssh_pub = Path(args.ssh_key).expanduser().read_text(encoding="utf-8").strip()

    # --- free-tier guard -----------------------------------------------------------------------
    live = [i for i in compute.list_instances(compartment_id=compartment).data
            if i.lifecycle_state not in ("TERMINATED", "TERMINATING")]
    existing = [i for i in live if i.display_name == args.name or i.shape == SHAPE]
    if existing:
        log(f"an A1 instance already exists: '{existing[0].display_name}' ({existing[0].lifecycle_state}); "
            "nothing to do")
        return 0
    used_ocpu = sum(i.shape_config.ocpus for i in live if i.shape == SHAPE)
    used_mem = sum(i.shape_config.memory_in_gbs for i in live if i.shape == SHAPE)
    if used_ocpu + args.ocpus > FREE_OCPUS or used_mem + args.memory > FREE_MEM_GB:
        log(f"refusing: would exceed Always Free A1 limits ({FREE_OCPUS} OCPU / {FREE_MEM_GB} GB)")
        return 2
    boot_used = sum(b.size_in_gbs for ad in identity.list_availability_domains(compartment).data
                    for b in oci.core.BlockstorageClient(config).list_boot_volumes(
                        availability_domain=ad.name, compartment_id=compartment).data
                    if b.lifecycle_state != "TERMINATED")
    if boot_used + args.boot_gb > FREE_BOOT_GB:
        log(f"refusing: boot volumes would exceed {FREE_BOOT_GB} GB free storage")
        return 2

    ads = [a.name for a in identity.list_availability_domains(compartment).data]
    images = compute.list_images(compartment_id=compartment, operating_system="Canonical Ubuntu",
                                 operating_system_version="24.04", shape=SHAPE,
                                 sort_by="TIMECREATED", sort_order="DESC").data
    if not images:
        log("no Ubuntu 24.04 image for A1 found")
        return 2
    subnet_id = ensure_network(vn, oci, compartment)
    log(f"image {images[0].display_name}; ADs: {', '.join(ads)}; trying every ~{args.interval}s")
    telegram(env, f"🔎 Ищу свободный Oracle A1 ({args.ocpus:g} OCPU / {args.memory:g} GB): пробую каждые "
                  f"~{args.interval // 60} мин во всех зонах. Напишу, когда получится.")

    m = oci.core.models
    attempt = 0
    while True:
        for ad in ads:
            attempt += 1
            details = m.LaunchInstanceDetails(
                availability_domain=ad, compartment_id=compartment, display_name=args.name, shape=SHAPE,
                shape_config=m.LaunchInstanceShapeConfigDetails(ocpus=args.ocpus, memory_in_gbs=args.memory),
                source_details=m.InstanceSourceViaImageDetails(image_id=images[0].id,
                                                               boot_volume_size_in_gbs=args.boot_gb),
                create_vnic_details=m.CreateVnicDetails(subnet_id=subnet_id, assign_public_ip=True),
                metadata={"ssh_authorized_keys": ssh_pub},
            )
            try:
                inst = compute.launch_instance(details).data
            except oci.exceptions.ServiceError as e:
                text = f"{e.status} {e.code}: {e.message}"
                if e.status == 429:
                    log(f"#{attempt} {ad}: throttled, backing off")
                    time.sleep(60)
                    continue
                if e.status >= 500 or "capacity" in (e.message or "").lower():
                    log(f"#{attempt} {ad}: no capacity")
                    continue
                log(f"stopping on a non-capacity error: {text}")
                telegram(env, f"⚠️ Автоповтор Oracle остановлен: {text}")
                return 1
            log(f"created {inst.id}, waiting for RUNNING")
            inst = oci.wait_until(compute, compute.get_instance(inst.id), "lifecycle_state", "RUNNING",
                                  max_wait_seconds=900).data
            vnic_id = compute.list_vnic_attachments(compartment_id=compartment, instance_id=inst.id).data[0].vnic_id
            ip = vn.get_vnic(vnic_id).data.public_ip
            log(f"RUNNING, public IP {ip}")
            telegram(env, f"✅ Нашёл! Сервер Oracle A1 создан ({args.ocpus:g} OCPU / {args.memory:g} GB RAM) "
                          f"после {attempt} попыток.\nIP: {ip}\nВход: ssh -i a1_ssh ubuntu@{ip}\n"
                          "Автоповтор остановлен. Дальше — перенос Wayne на новый сервер (deploy/ORACLE.md).")
            return 0
        time.sleep(args.interval + random.randint(-30, 30))


if __name__ == "__main__":
    sys.exit(main())
