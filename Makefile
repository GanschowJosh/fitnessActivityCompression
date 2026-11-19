.PHONY: all
all: algos/md_ltc_norm_bin algos/md_ltc_euclid_bin

algos/md_ltc_norm_bin algos/md_ltc_euclid_bin: algos/%_bin: algos/%.c algos/md_ltc_io.c algos/md_ltc.h
	$(CC) $(CPPFLAGS) $(CFLAGS) $(LDFLAGS) -o $@ $< algos/md_ltc_io.c -lm
