<img src="custom_components/tesla_fleet_custom/brand/icon.png" alt="" width="96" align="right">

# Tesla Fleet Custom

A Home Assistant integration that reads and controls Tesla vehicles. All it needs is a refresh token from [tesla_auth](https://github.com/Edocsil90/tesla_auth): **no Tesla developer account required**.

It takes the same route as [alandtse/tesla](https://github.com/alandtse/tesla), but was written from scratch and uses no third-party libraries. Its domain is `tesla_fleet_custom`, so both can be installed side by side.

Requires Home Assistant 2026.2 or later.

> Independent project, not affiliated with Tesla, Inc.

## Getting started

1. **Install.** In HACS: ⋮ menu → *Custom repositories* → add the URL of this repository with the type *Integration* → download *Tesla Fleet Custom*. Or copy `custom_components/tesla_fleet_custom` to the `custom_components` folder of your configuration. Restart Home Assistant.
2. **Create the token.** Open `tesla_auth` on your computer, log in and copy the refresh token. Create one just for this integration.
3. **Set up.** *Settings → Devices & services → Add integration → Tesla Fleet Custom → tesla_auth*, and paste the refresh token.

The sensors work right away. The token is renewed automatically.

## Commands

| Your car | What you need |
|---|---|
| Accepts unsigned commands: generally Model S and X built before 2021 | Nothing |
| Requires signed commands: almost all others | A Bluetooth proxy at home, no developer account |

If you are not sure which one yours is, try *Flash lights*. A car that requires signing answers with "only accepts this command if it is signed".

### Bluetooth proxy, without a developer account

[TeslaBleHttpProxy](https://github.com/wimaha/TeslaBleHttpProxy) signs the commands with a key of your own and sends them over Bluetooth. It needs a device with Bluetooth and Docker, such as a Raspberry Pi, 5 to 10 metres from the car, and a car that supports phone keys.

1. Install TeslaBleHttpProxy 2.5 or later, following its instructions.
2. Open `http://PROXY_IP:8080/dashboard` and generate a key. *Charging Manager* only allows charging commands; *Owner* allows all of them.
3. With the car awake, enter the VIN, send the key and confirm with your key card on the centre console of the car.
4. In Home Assistant, open *Configure* on this integration and fill in *Bluetooth proxy URL*, for example `http://192.168.1.20:8080`.

| Over Bluetooth | Not available over Bluetooth |
|---|---|
| Lock and unlock, climate and temperature, start and stop charging, charge limit and current, charge port, frunk and trunk, Sentry Mode, horn, lights | Windows, Defrost, Keep, Dog and Camp modes, heated seats and steering wheel, Valet Mode, cabin overheat protection, software update, HomeLink, remote start |

The commands on the right are sent to Tesla and only work on cars that accept them unsigned. While the car is away from home, Bluetooth commands fail; reading data keeps working.

The proxy has no password: use it only on your local network.

### Fleet API, with a developer account

This is optional. If you have an app registered at [developer.tesla.com](https://developer.tesla.com), choose *My own Fleet API app* when you add the integration. Enter the region, the client ID, a refresh token of that app and the URL of [tesla-http-proxy](https://github.com/teslamotors/vehicle-command). The proxy must use HTTPS, because it receives the token, and the name in its certificate must match the one in the URL. The Fleet API is billed by usage. Tokens from `tesla_auth` do not work here.

## Entities

| Platform | Entities |
|---|---|
| Sensor | Battery, range, charging state, power, rate, current and voltage, energy added, time to full charge, charge limit, temperatures, odometer, gear, speed, power, pressure of the 4 tires, time and distance to arrival, software version, last update |
| Binary sensor | Online, asleep, cable connected, charging, scheduled charging and departure, parking brake, user present, 4 doors |
| Climate | On and off, temperature, Defrost, Keep, Dog and Camp modes |
| Lock | Doors, charge port latch |
| Cover | Frunk, trunk, charge port, windows, sunroof |
| Number | Charge limit, charging current |
| Select | Heating and cooling of each seat, steering wheel level, cabin overheat protection |
| Update | Software of the car, including installation |
| Switch | Charging, Sentry Mode, heated steering wheel, Valet Mode, polling |
| Button | Wake up, honk horn, flash lights, refresh data |
| Device tracker | Position of the car, destination of the active route |

- Rear seats, third row, steering wheel level and sunroof only appear if the car has them, and after the first reading with the car awake.
- The parking brake is derived from gear P, because the API does not report it directly.
- The charge port latch can only be opened. It closes by itself when a cable is plugged in.
- Valet Mode uses the valet PIN set on the screen of the car.
- The `unique_id` of each entity is `{vin}_{key}`.

## Sleep and battery drain

Requesting data from a parked car keeps it from falling asleep. That is why, in every cycle, the integration:

1. First reads the state (`online`, `asleep` or `offline`), which does not wake the car up.
2. Only requests data if the car is online.
3. Stops requesting data for the length of the sleep window after two readings without activity.

Activity means driving, charging, climate control or Sentry Mode being on, or someone being in the car.

| Option | Default | Effect |
|---|---|---|
| Normal interval | 600 s | Cycles while the car is parked or asleep |
| Interval while driving or charging | 300 s | Cycles while the car is active |
| Sleep window | 1260 s | Time without data requests; 0 turns it off |
| Wake up on start | No | Wakes the car up when Home Assistant starts |

A command wakes the car up if necessary. Shorter intervals raise the risk of Tesla limiting the requests and, with the Fleet API, the cost.

## PIN for critical commands

Unlocking the doors, opening the frunk, trunk, windows or sunroof, starting the car remotely and triggering HomeLink require a PIN of 4 to 8 digits. **Without a PIN these commands are blocked.** Set it under *Configure*, in the options of the integration. Five wrong PINs block these commands for 5 minutes, and each new lockout lasts twice as long as the previous one, up to one hour.

When you unlock the doors, the dashboard asks for the code. Covers in Home Assistant have no field for a code, so use the dedicated action:

```yaml
action: lock.unlock
target:
  entity_id: lock.your_tesla_doors
data:
  code: !secret tesla_pin
```

```yaml
action: tesla_fleet_custom.open_with_pin
target:
  entity_id: cover.your_tesla_frunk
data:
  pin: !secret tesla_pin
```

The actions `tesla_fleet_custom.remote_start` and `tesla_fleet_custom.trigger_homelink` take the car in `device_id` and the PIN in `pin`. Locking and closing never ask for a PIN.

## TeslaMate (MQTT)

If you already use TeslaMate with the MQTT integration of Home Assistant, turn on *Live updates from TeslaMate* in the options. Changes arrive within about a second, and requests to Tesla drop to one cycle every 30 minutes as a safety net.

The car is found through the topic `teslamate/cars/<id>/vin`. If your version of TeslaMate does not publish it, enter the car ID in the options. With `MQTT_NAMESPACE`, use the prefix `teslamate/<namespace>`.

TeslaMate does not publish Valet Mode, the heated steering wheel or the charge port latch. Those always come from the API.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| "Tesla refused this token" | Create a new token with `tesla_auth`. Tesla also refuses tokens depending on the TLS connection used to renew them; the integration uses the one that works today and tries the alternative if it fails |
| "Only accepts this command if it is signed" | Set up the Bluetooth proxy |
| "Bluetooth: ..." | The car is out of range, or the key is a *Charging Manager* key and the command requires *Owner* |
| "The certificate of the proxy is not trusted" | Fleet API only: enter the certificate file and check the name |
| "The Fleet API does not accept ownerapi tokens" | Choose *tesla_auth* in the first step |
| No location with the Fleet API | The token lacks the `vehicle_location` scope |
| Old values after a restart | The car is asleep; the sensors show the last known value |

To turn on detailed logging:

```yaml
logger:
  logs:
    custom_components.tesla_fleet_custom: debug
```

Tokens, VIN, PIN and coordinates are hidden in the log of the integration and in the diagnostics. See also [SECURITY.md](SECURITY.md).

## Recovery

**Home Assistant asks for a new login.** Create a new refresh token with `tesla_auth` and paste it into the request. Entities, history, PIN and options are kept.

**You restored a backup.** The token stored in the backup may have been replaced since. The integration then asks for a new login: follow the previous step.

**The disk is full or failed.** The log shows `Error writing config for core.config_entries`. The integration keeps working with the new token in memory, but that token is lost at the next restart. Fix the disk first, and only then restart. If a new login is requested, create another token.

**An update caused problems.** In HACS, download Tesla Fleet Custom again, choose the previous version from the list and restart Home Assistant.

**You forgot the PIN.** Set a new one under *Configure*. The old one is not needed.

## Coming from alandtse/tesla

You can keep both while you try this one, with a different refresh token in each. Turn off the polling switch in one of them, so that the car can fall asleep. The entities have new names, so dashboards and automations need to be updated. Energy products (Powerwall and solar panels) are not supported.

## Development

With Python 3.14:

```bash
pip install -r .github/requirements-audit.txt paho-mqtt pytest-homeassistant-custom-component==0.13.375 \
  -c https://raw.githubusercontent.com/home-assistant/core/2026.10.4/homeassistant/package_constraints.txt
ruff check . && ruff format --check .
bandit -r custom_components
pytest
```

## License

[MIT](LICENSE)
