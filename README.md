<div align="center">

<img src="docs/images/readme/logo.svg" alt="IsardVDI" width="320">

### We deploy desktops, and we do it in open source

IsardVDI is a Free Software desktop virtualization platform: create, configure and manage virtual desktops on your own servers, and use them from any device and location.

[![release](https://img.shields.io/badge/dynamic/json.svg?label=release&url=https://gitlab.com/api/v4/projects/21522757/releases&query=0.name&labelColor=114954&color=98dad3)](https://gitlab.com/isard/isardvdi/-/releases)
[![docker-compose](https://img.shields.io/badge/docker--compose-ready-98dad3.svg?labelColor=114954)](https://isard.gitlab.io/isardvdi-docs/systems/install/quickstart/)
[![docs](https://img.shields.io/badge/docs-latest-d6de95.svg?labelColor=114954)](https://isard.gitlab.io/isardvdi-docs/)
[![license](https://img.shields.io/badge/license-AGPL%20v3.0-eb9f84.svg?labelColor=114954)](LICENSE)

**[Quick start](https://isard.gitlab.io/isardvdi-docs/systems/install/quickstart/)** · **[Documentation](https://isard.gitlab.io/isardvdi-docs/)** · **[Website](https://www.isardvdi.com)** · **[Releases](https://gitlab.com/isard/isardvdi/-/releases)**

<img src="docs/images/readme/desktops.webp" alt="Desktops view with two running desktops open in SPICE viewers" width="100%">

</div>

## Table of contents

- [Features](#features)
- [See it in action](#see-it-in-action)
- [Quick start](#quick-start)
- [First steps](#first-steps)
- [Documentation](#documentation)
- [Upgrading](#upgrading)
- [Contributing](#contributing)
- [Support and contact](#support-and-contact)
- [License](#license)

## Features

| Feature | What it gives you |
|---|---|
| 🌐 **From any browser** | Open desktops straight from the browser, or with SPICE and RDP clients for full performance |
| 🖥️ **Any operating system** | Run any system that QEMU/KVM supports |
| 🎮 **GPU support** | Share NVIDIA GPUs between desktops with vGPU profiles, and book them in advance |
| 🔑 **Your existing accounts** | Log in with LDAP, SAML or Google, or with local users |
| ⚡ **Fast** | Start a desktop and connect to it in seconds |
| 📦 **Easy to install** | Deploy it in minutes with Docker Compose |
| 📈 **Scalable** | Add or remove hypervisors as your needs change |

## See it in action

<table>
  <tr>
    <td width="50%"><img src="docs/images/readme/viewer.webp" alt="Ubuntu desktop open in the web viewer"><br><b>Web viewer</b>: use a desktop straight from the browser</td>
    <td width="50%"><img src="docs/images/readme/direct-viewer.webp" alt="Direct viewer page of a shared desktop"><br><b>Direct viewer</b>: share a desktop with a link, no user account needed</td>
  </tr>
  <tr>
    <td colspan="2"><img src="docs/images/readme/templates.webp" alt="Templates list" width="100%"><br><b>Templates</b>: prepare a desktop once and create as many identical ones as you need</td>
  </tr>
  <tr>
    <td colspan="2"><img src="docs/images/readme/deployments.webp" alt="Choosing the users of a deployment, over the videowall with their desktops" width="100%"><br><b>Deployments</b>: choose the users or groups, give each one a desktop and watch them all live on the videowall</td>
  </tr>
</table>

## Quick start

You need a Linux machine with virtualization enabled, Docker and Docker Compose ([full requirements](https://isard.gitlab.io/isardvdi-docs/systems/install/requirements/)).

```sh
git clone https://gitlab.com/isard/isardvdi
cd isardvdi
cp isardvdi.cfg.example isardvdi.cfg
./build.sh
docker compose pull
docker compose up -d
```

The first start takes about a minute. Then open <https://localhost> and log in with user `admin` and password `IsardVDI`. Change that password before giving anyone else access.

> **New interface**: the screenshots and steps in this README show the new interface, but a fresh installation opens the old one. To have both, with a button to switch between them, set `FRONTEND_MODE=all` in `isardvdi.cfg` and run `./build.sh` and `docker compose up -d` again. [More about interface modes](https://isard.gitlab.io/isardvdi-docs/systems/configuration/frontend_mode/)

More details in the [Quick start guide](https://isard.gitlab.io/isardvdi-docs/systems/install/quickstart/).

## First steps

### 1. Get a desktop

| You want to… | Do this |
|---|---|
| **Try a ready-made desktop** | As an administrator, open `Downloads` in the administration panel, register the installation if asked and download one. It will appear in your desktops. [Guide](https://isard.gitlab.io/isardvdi-docs/admin/operation/updates/) |
| **Install your own system** | In `Media`, click `New media` and paste the URL of an ISO. When the download finishes, click `Create desktop from media`. [Guide](https://isard.gitlab.io/isardvdi-docs/user/media/) |
| **Start from a template** | In `Desktops`, click `New desktop` and choose a template. [Guide](https://isard.gitlab.io/isardvdi-docs/user/create_desktop/) |

### 2. Turn it into a template

A template is a frozen copy of a desktop. Install and configure a desktop once, and create as many identical ones as you need.

In `Templates`, click `New Template`, choose the desktop, fill in the form and click `Create Template`. Your original desktop stays available. [Guide](https://isard.gitlab.io/isardvdi-docs/user/templates/)

### 3. Hand out desktops

- **With a group**: in `Deployments`, click `New Deployment` to give each user their own desktop, then watch them all on the videowall. [Guide](https://isard.gitlab.io/isardvdi-docs/user/deployments/)
- **With one person**: choose `Direct Link` in the desktop menu and send them the link. Anyone who has it can use the desktop. [Guide](https://isard.gitlab.io/isardvdi-docs/user/direct_viewer/)

## Documentation

| If you… | Read |
|---|---|
| Use virtual desktops | [User manual](https://isard.gitlab.io/isardvdi-docs/user/) |
| Manage users, templates and resources | [Administration manual](https://isard.gitlab.io/isardvdi-docs/admin/) |
| Install and maintain the platform | [Systems manual](https://isard.gitlab.io/isardvdi-docs/systems/) |
| Integrate with IsardVDI | [API reference](https://isard.gitlab.io/isardvdi-docs/reference/api/) |

## Upgrading

IsardVDI follows a rolling-release model: every change is a new version, and only the latest one is supported. Before upgrading, read the [release notes](https://gitlab.com/isard/isardvdi/-/releases) and follow the [upgrade guide](https://isard.gitlab.io/isardvdi-docs/systems/updates/upgrade/).

## Contributing

Development happens on [GitLab](https://gitlab.com/isard/isardvdi). You can [open an issue](https://gitlab.com/isard/isardvdi/-/work_items) to report a bug or suggest an idea, or send a merge request. Read [CONTRIBUTING.md](CONTRIBUTING.md) first. Happy hacking! :D

## Support and contact

- **Questions about the software**: [open an issue](https://gitlab.com/isard/isardvdi/-/work_items)
- **Professional paid support and anything else**: [info@isardvdi.com](mailto:info@isardvdi.com)
- **Follow us**: [website](https://www.isardvdi.com) · [Mastodon](https://fosstodon.org/@isard) · [Twitter](https://twitter.com/isard_vdi)

## License

IsardVDI is licensed under the AGPL v3.0. You can read the [full license](LICENSE).
