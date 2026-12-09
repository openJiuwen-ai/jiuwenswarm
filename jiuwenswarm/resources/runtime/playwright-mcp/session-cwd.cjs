// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
'use strict';

// The SDK keeps endpoint metadata in its cwd. Playwright must still resolve
// relative arguments and enforce file access against its original workspace.
const workdir = process.env.JIUWENSWARM_PLAYWRIGHT_LAUNCH_CWD;
if (workdir) {
  process.chdir(workdir);
  delete process.env.JIUWENSWARM_PLAYWRIGHT_LAUNCH_CWD;
}
