<p align="center">
  <img src="docs/assets/nanoavatar.svg" width="100%" alt="NanoAvatar · On-device HD avatar model">
</p>

<p align="center"><strong>Real-time HD avatars, even on a phone from 2021.</strong><br>
NanoAvatar runs the entire model on the phone, so you don’t need a cloud GPU.</p>

<p align="center">
  <a href="https://github.com/wpydcr/NanoAvatar/releases/download/v0.9.5/NanoAvatar-0.9.5.zip"><strong>Download Python SDK + sample avatar ↗</strong></a> &nbsp;·&nbsp; <a href="docs/python-sdk.en-US.md">SDK guide</a> &nbsp;·&nbsp; <a href="docs/api.en-US.md">API reference</a>
</p>

https://github.com/user-attachments/assets/6247058d-918b-4269-986c-0a0812d1b989

## Quick start

Email `wpyyym@gmail.com` to request a test API key.

## On-device benchmarks

<table>
  <thead>
    <tr>
      <th align="left">Phone</th>
      <th align="left">Snapdragon</th>
      <th align="right">Peak model FPS</th>
      <th align="right">Best time to first frame</th>
      <th>Process memory (PSS)</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td>Xiaomi 12 Pro (2021)</td>
      <td>8 Gen 1</td>
      <td align="right"><strong>29.97</strong></td>
      <td align="right">112 ms</td>
      <td rowspan="3" align="center"><strong>≈0.2GiB</strong></td>
    </tr>
    <tr>
      <td>OnePlus 12</td>
      <td>8 Gen 3</td>
      <td align="right"><strong>50.28</strong></td>
      <td align="right">76 ms</td>
    </tr>
    <tr>
      <td>OnePlus 15</td>
      <td>8 Elite Gen 5</td>
      <td align="right"><strong>79.75</strong></td>
      <td align="right">39 ms</td>
    </tr>
  </tbody>
</table>

## Commercial use

| On-device SDK license | Hosted API |
|:--|:--|
| Integrate the model into your app and run it locally on your users’ phones. | Use the Python SDK to connect to the API. We can deploy it near your users to reduce latency. Estimated cost is **under $1 per hour**. |

**Sales inquiries** &nbsp; `wpyyym@gmail.com`

The files in this repository are licensed under [CC BY-NC 4.0](LICENSE).
