# Security policy

## Reporting a vulnerability

Do not open a public issue. Use [GitHub's private reporting](https://github.com/Edocsil90/tesla_fleet_custom/security/advisories/new), in English or Portuguese, and include:

- the version of the integration and of Home Assistant;
- the steps to reproduce the problem;
- the impact you expect.

Never include real tokens, authorization codes, VINs, PINs or locations. Allow time for a fix to be published before you disclose the problem.

Only the latest version receives security fixes.

## Creating tokens safely

1. Download `tesla_auth` only from its [official releases](https://github.com/Edocsil90/tesla_auth/releases/latest).
2. Run it on a computer you trust and check that the login page is `auth.tesla.com`.
3. Copy the refresh token with the **Copy** button and paste it directly into Home Assistant.
4. Clear the clipboard. Do not keep the token in files, notes, chats or screenshots.
5. Do not share the output of `--debug` or `--print`.

The refresh token gives access to your account. Treat it like your password.

## Rotating credentials

- The refresh token changes with every renewal, and the integration stores the new one right away. Do not use the same token in another application: create one for each.
- If you suspect a leak, change the password of your Tesla account, which invalidates the tokens, and create new ones. With a Fleet API app, also revoke its access in your Tesla account.
- If you lose the private key of a proxy, remove the virtual key on the screen of the car.
- Change the PIN when someone who knew it no longer needs it.

## What the integration does

- **TLS:** certificates are always verified. A CA certificate you provide only applies to the proxy, never to Tesla's servers.
- **No redirects:** a redirect could send the token to another server.
- **Validation:** the types, limits and size of every response are checked. An invalid value is ignored.
- **Log and diagnostics:** tokens, VIN, PIN and coordinates are replaced with `***REDACTED***`.
- **Bluetooth proxy:** it never receives tokens, and only local addresses are accepted.
- **PIN:** stored only as a salted scrypt hash. Without a PIN, the commands that give physical access are blocked, and five wrong attempts block them for 5 minutes. Each new lockout lasts twice as long, up to one hour.
- **Closed list of commands:** the client can only send the commands defined in the code.

## What it cannot protect

- **Tokens on disk:** Home Assistant stores them unencrypted in `.storage/core.config_entries`. Protect access to the system and encrypt your backups.
- **PIN in the history:** Home Assistant records action calls with their data, including the PIN, in its database. To prevent that:

  ```yaml
  recorder:
    exclude:
      event_types:
        - call_service
  ```

- **Short PIN:** it protects against accidental taps, faulty automations and other users of the dashboard. It does not protect against anyone with administrator access or access to the files.
- **VIN outside the integration:** the `unique_id` of the entities contains the VIN, so the entity registry and some messages of Home Assistant itself can show it.
- **Bluetooth proxy:** TeslaBleHttpProxy has no authentication. Anyone on your network can send commands to the car without the PIN. Use a *Charging Manager* key if you only need to control charging, and do not expose the port to the internet.
- **MQTT brokers:** TeslaMate publishes the location and the VIN to the broker. Use authentication and TLS.

## Automated checks

Every push and pull request goes through the tests, Bandit and Ruff. Dependabot keeps the tools and the actions up to date.
