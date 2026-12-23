# Where the data in this folder comes from

The files here are not all under this project's MIT licence.

## register.csv.zst

Contains information from the Ofcom Wireless Telegraphy Register (WTR), © Ofcom copyright 2026.
Contains public sector information licensed under the
[Open Government Licence v3.0](https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/).

- Source: <https://static.ofcom.org.uk/static/radiolicensing/html/register/WTR.csv>, file dated 22 December 2026.
- Modified: only transmitters from 24 MHz to 6 GHz. Every licence held under a person's name is left out. The licence
  number, the exact position and most other columns are left out. Positions are rounded to 0.01 degrees. A licence
  holder is named only when a word in the name, such as "Ltd" or "Council", shows that it is an organisation. All other
  names are blank, and those rows have no position.
- Not endorsed by Ofcom. Ofcom does not guarantee that the register is accurate or up to date.

## allocations.json

From the data file of the United Kingdom Frequency Allocation Table, © Ofcom. Its permission notice is inside the file.

## bandplan.toml and channels.toml

Written for airsweeper, under the MIT licence. Each entry names the public document that it follows.
