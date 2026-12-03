# ha-addons-tocadiscos

Home Assistant add-on repository with one add-on:

- **Sendspin Source (tocadiscos)**: captures a USB line-in (e.g. a Behringer UCA222 fed by a turntable)
  and offers it to Music Assistant as a Sendspin "source" (Live Input).
  Uses the official [sendspin-python-cli](https://github.com/Sendspin/sendspin-python-cli), pinned to a commit
  on `main` that adds `sendspin source` (not in the 9.1.0 release yet). Experimental and untested end to end.

Add this repository in Home Assistant: Settings, Add-ons, Add-on store, menu, Repositories.
