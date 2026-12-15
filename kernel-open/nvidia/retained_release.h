/* SPDX-License-Identifier: MIT */
#ifndef NV_RS_RETAINED_RELEASE_H
#define NV_RS_RETAINED_RELEASE_H

struct dentry;

/* debugfs nvidia_rs/release_retained: FLR an unbound GPU, then free the memory held since its failed teardown. */
void nv_rs_retained_release_register(struct dentry *root);

#endif
