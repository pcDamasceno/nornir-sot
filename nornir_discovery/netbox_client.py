"""
NetBox client - handles all NetBox API interactions via pynetbox.
"""

from __future__ import annotations

import logging
from datetime import datetime

import pynetbox

logger = logging.getLogger(__name__)


class NetboxClient:
    def __init__(self, url: str, token: str, validate_certs: bool = False):
        self.nb = pynetbox.api(url, token=token)
        if not validate_certs:
            import requests
            session = requests.Session()
            session.verify = False
            requests.packages.urllib3.disable_warnings()
            self.nb.http_session = session

    def test_connection(self) -> bool:
        try:
            self.nb.status()
            logger.info("NetBox API connection successful")
            return True
        except Exception as e:
            logger.error(f"NetBox API connection failed: {e}")
            return False

    def _get_or_create(
        self, endpoint, lookup: dict, payload: dict, label: str
    ) -> object:
        obj = endpoint.get(**lookup)
        if obj:
            logger.debug(f"{label} already exists (id={obj.id})")
            return obj

        try:
            obj = endpoint.create(**payload)
        except pynetbox.RequestError:
            # Nornir runs hosts in parallel, so another worker may create the
            # same shared object (role, site, ...) between our get and create;
            # NetBox then answers 400 "already exists". Re-read instead of
            # failing the whole host.
            obj = endpoint.get(**lookup)
            if obj:
                return obj
            raise

        logger.info(f"Created {label} (id={obj.id})")
        return obj

    # ── Site ──────────────────────────────────────────────────────────

    def ensure_site(self, name: str, tenant: str = "DB_NET") -> object:
        slug = name.lower().replace(" ", "-")
        site = self.nb.dcim.sites.get(slug=slug)
        if site:
            logger.info(f"Site '{name}' already exists (id={site.id})")
            return site

        # Ensure tenant exists
        tenant_obj = self._ensure_tenant(tenant)

        return self._get_or_create(
            self.nb.dcim.sites,
            lookup={"slug": slug},
            payload={
                "name": name,
                "slug": slug,
                "status": "active",
                "tenant": tenant_obj.id if tenant_obj else None,
                "description": f"Auto-discovered site: {name}",
            },
            label=f"site '{name}'",
        )

    # ── Manufacturer ─────────────────────────────────────────────────

    def ensure_manufacturer(self, name: str) -> object:
        slug = name.lower().replace(" ", "-")
        return self._get_or_create(
            self.nb.dcim.manufacturers,
            lookup={"slug": slug},
            payload={"name": name, "slug": slug},
            label=f"manufacturer '{name}'",
        )

    # ── Device Type ──────────────────────────────────────────────────

    def ensure_device_type(self, model: str, manufacturer_id: int) -> object:
        slug = model.lower().replace(" ", "-")
        return self._get_or_create(
            self.nb.dcim.device_types,
            lookup={"slug": slug},
            payload={"model": model, "slug": slug, "manufacturer": manufacturer_id},
            label=f"device type '{model}'",
        )

    # ── Device Role ──────────────────────────────────────────────────

    def ensure_device_role(self, name: str) -> object:
        slug = name.lower().replace(" ", "-")
        return self._get_or_create(
            self.nb.dcim.device_roles,
            lookup={"slug": slug},
            payload={"name": name, "slug": slug},
            label=f"device role '{name}'",
        )

    # ── Platform ─────────────────────────────────────────────────────

    def ensure_platform(self, name: str) -> object:
        slug = name.lower().replace(" ", "-")
        return self._get_or_create(
            self.nb.dcim.platforms,
            lookup={"slug": slug},
            payload={"name": name, "slug": slug},
            label=f"platform '{name}'",
        )

    # ── Tenant ───────────────────────────────────────────────────────

    def _ensure_tenant(self, name: str) -> object:
        slug = name.lower().replace(" ", "-").replace("_", "-")
        return self._get_or_create(
            self.nb.tenancy.tenants,
            lookup={"slug": slug},
            payload={"name": name, "slug": slug},
            label=f"tenant '{name}'",
        )

    # ── Device ───────────────────────────────────────────────────────

    def ensure_device(
        self, name: str, site_id: int, device_type_id: int,
        device_role_id: int, platform_id: int,
        serial: str = "", comments: str = "",
    ) -> object:
        return self._get_or_create(
            self.nb.dcim.devices,
            lookup={"name": name},
            payload={
                "name": name,
                "site": site_id,
                "device_type": device_type_id,
                "role": device_role_id,
                "platform": platform_id,
                "serial": serial,
                "status": "active",
                "comments": comments,
            },
            label=f"device '{name}'",
        )

    # ── Interfaces ───────────────────────────────────────────────────

    def ensure_interface(self, device_id: int, intf: dict) -> object | None:
        name = intf["name"]
        existing = self.nb.dcim.interfaces.get(device_id=device_id, name=name)
        if existing:
            logger.debug(f"Interface '{name}' already exists on device {device_id}")
            return existing

        payload = {
            "device": device_id,
            "name": name,
            "type": intf.get("type", "other"),
            "enabled": intf.get("enabled", True),
        }
        if intf.get("mac_address"):
            payload["mac_address"] = intf["mac_address"]
        if intf.get("mtu"):
            payload["mtu"] = intf["mtu"]
        if intf.get("description"):
            payload["description"] = intf["description"]
        if intf.get("speed"):
            payload["speed"] = intf["speed"]

        try:
            iface = self.nb.dcim.interfaces.create(**payload)
            logger.debug(f"Created interface '{name}' (id={iface.id})")
            return iface
        except Exception as e:
            logger.warning(f"Failed to create interface '{name}': {e}")
            return None

    # ── VRF ──────────────────────────────────────────────────────────

    def ensure_vrf(self, name: str) -> object:
        return self._get_or_create(
            self.nb.ipam.vrfs,
            lookup={"name": name},
            payload={"name": name},
            label=f"VRF '{name}'",
        )

    # ── IP Addresses ─────────────────────────────────────────────────

    def ensure_ip_address(
        self, address: str, interface_id: int, vrf_id: int | None = None,
        status: str = "active", role: str = "", description: str = "",
    ) -> object | None:
        params = {"address": address}
        if interface_id:
            params["interface_id"] = interface_id

        existing = self.nb.ipam.ip_addresses.filter(**params)
        for ip in existing:
            if ip.assigned_object_id == interface_id:
                logger.debug(f"IP '{address}' already assigned to interface {interface_id}")
                return ip

        payload = {
            "address": address,
            "status": status,
            "assigned_object_type": "dcim.interface",
            "assigned_object_id": interface_id,
        }
        if vrf_id:
            payload["vrf"] = vrf_id
        if role:
            payload["role"] = role
        if description:
            payload["description"] = description

        try:
            ip = self.nb.ipam.ip_addresses.create(**payload)
            logger.debug(f"Created IP '{address}' (id={ip.id})")
            return ip
        except Exception as e:
            logger.warning(f"Failed to create IP '{address}': {e}")
            return None

    def set_primary_ip(self, device_id: int, ip_id: int, family: str = "ipv4"):
        device = self.nb.dcim.devices.get(device_id)
        if not device:
            return
        field = "primary_ip4" if family == "ipv4" else "primary_ip6"
        device.update({field: ip_id})
        logger.info(f"Set {field} on device {device.name} to ip_id={ip_id}")

    # ── Cables ───────────────────────────────────────────────────────

    def create_cable(
        self, a_intf_id: int, b_intf_id: int,
        cable_type: str = "cat6", status: str = "connected", label: str = "",
    ) -> object | None:
        # Check if cable already exists on either termination
        existing_a = self.nb.dcim.interfaces.get(a_intf_id)
        if existing_a and existing_a.cable:
            logger.debug(f"Cable already exists on interface {a_intf_id}")
            return None

        try:
            cable = self.nb.dcim.cables.create(
                a_terminations=[{"object_type": "dcim.interface", "object_id": a_intf_id}],
                b_terminations=[{"object_type": "dcim.interface", "object_id": b_intf_id}],
                type=cable_type,
                status=status,
                label=label,
            )
            logger.info(f"Created cable between interfaces {a_intf_id} <-> {b_intf_id}")
            return cable
        except Exception as e:
            logger.warning(f"Failed to create cable: {e}")
            return None

    def get_device(self, name: str) -> object | None:
        return self.nb.dcim.devices.get(name=name)

    def get_interface(self, device_id: int, name: str) -> object | None:
        return self.nb.dcim.interfaces.get(device_id=device_id, name=name)
