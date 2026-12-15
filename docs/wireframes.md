# Wireframes

Design canvas: https://claude.ai/artifact/FoHggMm2H2kkLGMLZboJS2

The canvas is private to its owner until it is shared from its Share menu. It has two pages, and screens link to each other in Play mode.

The app's colours and sizes live in [mobile_app/src/theme.ts](../mobile_app/src/theme.ts), and its shared button, card and banner components in [mobile_app/src/ui.tsx](../mobile_app/src/ui.tsx). Use those for new screens so they match the wireframes.

## Rider app

| Wireframe | Screen in the app | Status |
| --- | --- | --- |
| 01 Sign in | [login.tsx](../mobile_app/src/app/login.tsx) | Built. Language switch and sign-up not built |
| 02 Home map | [index.tsx](../mobile_app/src/app/index.tsx) | Wallet, package and ride card built. The map with bikes, spots and the service area needs a map library and the geofence API |
| 03 Scan bike | [scan.tsx](../mobile_app/src/app/scan.tsx), [QrInput.tsx](../mobile_app/src/QrInput.tsx) | Built |
| 04 Confirm unlock | – | Not built: needs a bike details endpoint (battery, siren check) |
| 05 Unlocking | [unlock.tsx](../mobile_app/src/app/unlock.tsx) | Built |
| 06a Unlock timed out | [unlock.tsx](../mobile_app/src/app/unlock.tsx) | Built |
| 06b Bike unavailable | [unlock.tsx](../mobile_app/src/app/unlock.tsx) | Built; shown for `bike_unavailable` |
| 07 Active ride | [ride.tsx](../mobile_app/src/app/ride.tsx) | Timer built. Map, distance, cost and offline note not built |
| 08 Near the boundary | – | Theft detection feature: needs `GET /geofences/active` |
| 09 Outside service area | – | Theft detection feature |
| 10 Ride ended by system | – | Theft detection feature: needs `end_reason = system_theft` |
| 11 Scan parking spot | [park.tsx](../mobile_app/src/app/park.tsx), [QrInput.tsx](../mobile_app/src/QrInput.tsx) | Built. Nearby free spots list not built |
| 12 Can't park here | [ending.tsx](../mobile_app/src/app/ending.tsx) | Built |
| 13 Ride summary | [ending.tsx](../mobile_app/src/app/ending.tsx) | Built (spot and charge). Route map and distance not built |
| 14 Wallet and packages | – | Not built: needs package and top-up endpoints |
| 15 Ride history | – | Not built: needs a ride history endpoint |

## Operator dashboard

| Wireframe | Status |
| --- | --- |
| D0 Operator sign in | Not built (theft detection, Stage 5) |
| D1 Live map and alerts | Not built (theft detection, Stage 9) |
| D2 Alert detail and actions | Not built (theft detection, Stage 9) |
| D3 Bike health | Not built (theft detection) |
| D4 Bike detail, detection settings and test scenarios | Not built (theft detection, Stage 9) |
| D5 Alert: left the service area in a ride | Not built (theft detection, if time allows) |
| D6 Service area | Not built (theft detection, if time allows) |
