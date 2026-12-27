# OpenRazer's driver as a library, for computers where no kernel module can or should be added.
OPENRAZER ?= ../third_party/openrazer/driver
OBJECTS = razermouse_driver.o razerkbd_driver.o razeraccessory_driver.o razerkraken_driver.o razercommon.o razerchromacommon.o host.o
CFLAGS += -std=gnu11 -O2 -fPIC -I. -Wall -Wno-unused
librazer.so: $(OBJECTS)
	$(CC) -shared -Wl,--no-undefined -o $@ $^ -lpthread
%.o: $(OPENRAZER)/%.c shim.h
	$(CC) $(CFLAGS) -c $< -o $@
host.o: host.c shim.h
	$(CC) $(CFLAGS) -c $< -o $@
clean:
	rm -f *.o librazer.so
