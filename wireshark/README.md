# Wireshark dissector for ABRP

`abrp.lua` shows ABRP messages field by field in Wireshark and TShark. I test it with TShark 4.6.4 and 4.2.2.

## Load it

For one run of TShark:

```
tshark -X lua_script:wireshark/abrp.lua -r capture.pcapng
```

For Wireshark, copy `abrp.lua` into your personal Lua plugin folder (Help, About Wireshark, Folders shows where it is). After that, leave out the `-X` option above, because loading the same protocol twice is an error.

On Ubuntu 26.04 TShark may say that you have no permission to read the script or the capture. That is AppArmor, which only lets it read files under `/tmp`, so copy both there first.

## Try it

`tests/golden/abrp-clear.pcap` has one message of every kind, without TLS:

```
tshark -X lua_script:wireshark/abrp.lua -d tcp.port==61179,abrp -r tests/golden/abrp-clear.pcap
```

The `-d` option (Decode As in Wireshark) is only for captures without TLS like this one. Real ABRP always runs inside TLS on port 61179, so the script registers itself for that port on the TLS side. If it also took the TCP port, it would get the encrypted stream before TLS has a chance to decrypt it.

`tests/golden/abrp-tls.pcapng` is a session inside TLS. Its keys are in the file, so there is nothing to set up:

```
tshark -X lua_script:wireshark/abrp.lua -Y abrp -r tests/golden/abrp-tls.pcapng
```

If you have a capture and a TLS key log in two files, this puts them together:

```
editcap --inject-secrets tls,keys.log in.pcap out.pcapng
```

## Record the lab

With the lab in containers (`make lab-up`), this records everything that gw-noc exchanges with other domains in 10 seconds:

```
make capture DURATION=10
```

The result is `run/capture.pcapng` with the TLS keys inside. It needs `editcap`, which comes with TShark. To see the messages and the requests:

```
cp run/capture.pcapng wireshark/abrp.lua /tmp
tshark -X lua_script:/tmp/abrp.lua -Y "abrp || http" -r /tmp/capture.pcapng
```

A TLS connection can only be decrypted if its first packets are in the file. That is why all sessions of gw-noc begin anew when the recording starts, one after the other, and for a moment gw-noc has no routes through that neighbor. The HTTPS connections for requests are left alone. A gateway keeps an idle one for 20 seconds and uses it again, so wait that long after your last request, or it stays encrypted.

## Read the path

The Info column prints the nearest domain first, so `path [hub.example east.example]` is a route that east.example announced and hub.example passed on. In the packet details it is the other way round. There the hops are in the order they have on the wire, with the origin first.

## Filters

| Filter | Finds |
|---|---|
| `abrp.type == 3` | Every NOTIFICATION, so every session that one side closed for a reason |
| `abrp.update.capability contains "change.apply"` | Announcements for one capability |
| `abrp.path.domain == "rogue.example"` | Routes that went through a domain |
| `abrp.malformed` | Messages that break the format, with the reason in the expert info |

All field names are in Section 7.4 of `PROJECT_SPEC.md`.

The dissector does not check signatures. A forged route with clean fields looks fine here, and the gateway is what refuses it.
