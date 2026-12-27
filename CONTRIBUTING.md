# Helping out

**Your device is not supported?** Open it in RazerHub and press *Report it on GitHub* (or copy its details into
the *Hardware support* form). No programming needed. Devices marked *Experimental* need people who own one: tell us
what works and what does not.

**Working on the code**

```bash
make -C native                            # OpenRazer's driver as a library (once)
python3 -m razerhub                       # run from the source
python3 -m unittest discover -s tests     # tests; no Razer hardware needed
cd installer && cargo run -- --demo choices   # look at a page of the installer without installing anything
installer/build.sh                        # the file people download (needs podman)
```

- A device is a class with a list of `Feature` objects (`razerhub/devices/base.py`). The window, the command line
  and the profiles are made from that list.
- When adding hardware you do not own, only read until the user changes a setting, and set `experimental = True`.
- Do not paste code from Synapse. Describe the bytes you saw.
- `third_party/openrazer` is OpenRazer unchanged; its README says how to update it. New devices usually arrive that way,
  so ask for them [there](https://github.com/openrazer/openrazer) too. `tools/compare_driver.py` compares the library
  with the kernel module on a computer that has it loaded.
