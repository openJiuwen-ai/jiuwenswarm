// 三个微基准共用的 tiling 与下标计算
//
// 设计约定：
//   - 每个核函数都按 (GetBlockNum, GetBlockIdx) 把自己负责的区间切成
//     [start, start+len)，再按 tilePixels 分块搬运/计算；
//   - 所有下标计算都用 uint32_t，避免核上 64 位运算；
//   - 尾块（len 不是 tilePixels 整数倍）必须走同一套代码路径，不能依赖
//     "输入长度一定是 tile 整数倍" 这种隐含假设。

#pragma once

#include <cstdint>

#include "kernel_operator.h"

// 像素格式：RGBA 四通道 fp32（HDR 目标），16 字节/像素
constexpr uint32_t kChannels = 4;
constexpr uint32_t kBytesPerPixel = kChannels * sizeof(float);

// 把 total 个像素按 block 数均分，返回本 block 负责的 [start, start+len)
// blockNum 大于实际需要时，多出来的 block 拿到 len == 0，必须直接返回。
__aicore__ inline void CalcBlockRange(uint32_t total, uint32_t& start, uint32_t& len) {
    const uint32_t blocks = AscendC::GetBlockNum();
    const uint32_t bid = AscendC::GetBlockIdx();

    if (blocks == 0 || total == 0 || bid >= blocks) {
        start = 0;
        len = 0;
        return;
    }

    // 向上取整，保证 blocks * per >= total
    uint32_t per = total / blocks + ((total % blocks) != 0 ? 1 : 0);
    // 按 2 像素对齐：fp32 RGBA 下 2 像素 = 32 字节，而 DataCopy 要求搬运字节数
    // 是 32 的整数倍，否则尾块会被静默截断（真机上实测：4K 采样尾部 40 像素丢失）。
    per = (per + 1u) & ~1u;
    start = bid * per;
    if (start >= total) {
        len = 0;
        return;
    }
    const uint32_t remain = total - start;
    len = (per < remain) ? per : remain;
}

// 当前 tile 的像素数（处理尾块）
__aicore__ inline uint32_t TileLen(uint32_t len, uint32_t done, uint32_t tilePixels) {
    const uint32_t remain = len - done;
    return (remain < tilePixels) ? remain : tilePixels;
}
