// NPU 降噪内核：可分离 5-tap (1,4,6,4,1)，定点整数语义。
//
// 关键设计：设备端**不做除法**。两级的和分别不超过 4080 和 65416，都 < 2^24，
// 用 float32 表示是精确的，因此 NPU 与 CPU 参考实现逐位一致由构造保证。
// 最终的一次性 (x+128)>>8 在主机侧完成。
//
// 性能要点：
//   垂直通道——移位量是 wp 个 float（2624 B = 82x32 B），天然 32B 对齐，直接向量。
//   水平通道——移位量是 ±1/±2 个 float（4/8 B），不满足 32B 对齐，写成
//              Muls(dst, rows[base-2], ...) 会在真机上报 507035（内核陷阱）。
//              改用 Gather：它的 srcOffset 是逐元素字节偏移，允许 4 字节粒度，
//              偏移表每个 block 只建一次，于是整行 640 像素由向量指令完成。
//
// 输入是已做过边缘复制补边的浮点平面（主机侧构造），因此内核里没有边界分支：
//   P    : WP x HP，有效区位于 (yp in [2, 2+H), xp in [PADL, PADL+W))
//   H 通道: P1[yp][xp] = 1*a + 4*b + 6*c + 4*d + 1*e   （沿 x）
//   V 通道: P2[yp][xp] = 1*A + 4*B + 6*C + 4*D + 1*E   （沿 y）

#include "kernel_operator.h"

using namespace AscendC;

namespace {

constexpr uint32_t kPadL = 8;   // 左补边（同时保证 32B 对齐：8 float = 32 B）
constexpr uint32_t kTileRows = 8;
constexpr uint32_t kVTileRows = 8;

}  // namespace

// 水平通道：一次搬 kTileRows 整行（连续），再用 Gather 做 5-tap。
// 行宽 WP 是 32B 的整数倍，tile 字节数 = 8*WP*4 = 20992，也是 32B 的整数倍。
extern "C" __global__ __aicore__ void denoise_h_kernel(__gm__ uint8_t* src, __gm__ uint8_t* dst,
                                                       uint32_t totalRows, uint32_t wp, uint32_t w,
                                                       uint32_t padl) {
    GlobalTensor<float> gSrc;
    GlobalTensor<float> gDst;
    gSrc.SetGlobalBuffer((__gm__ float*)src);
    gDst.SetGlobalBuffer((__gm__ float*)dst);

    TPipe pipe;
    TQue<TPosition::VECIN, 1> queIn;
    TQue<TPosition::VECOUT, 1> queOut;
    TQue<TPosition::VECCALC, 1> queCal;
    TBuf<TPosition::VECCALC> bufOff;
    pipe.InitBuffer(queIn, 1, kTileRows * wp * sizeof(float));
    pipe.InitBuffer(queOut, 1, kTileRows * wp * sizeof(float));
    pipe.InitBuffer(queCal, 1, w * sizeof(float));
    pipe.InitBuffer(bufOff, 5 * w * sizeof(uint32_t));

    const uint32_t blocks = GetBlockNum();
    const uint32_t bid = GetBlockIdx();
    if (blocks == 0 || totalRows == 0) {
        return;
    }
    const uint32_t per = totalRows / blocks + ((totalRows % blocks) != 0 ? 1 : 0);
    const uint32_t start = bid * per;
    if (start >= totalRows) {
        return;
    }
    uint32_t end = start + per;
    if (end > totalRows) {
        end = totalRows;
    }

    // 偏移表：第 k 个权重取的是 x 方向偏移 (padl - 2 + k + i) 个 float。
    // 5*640 = 3200 次标量写，每个 block 只做一次，相对于逐像素扫描可以忽略。
    LocalTensor<uint32_t> offs = bufOff.Get<uint32_t>();
    for (uint32_t k = 0; k < 5; ++k) {
        for (uint32_t i = 0; i < w; ++i) {
            offs.SetValue(k * w + i, (padl - 2 + k + i) * (uint32_t)sizeof(float));
        }
    }
    // 标量写完、向量读之前要过一道屏障
    PipeBarrier<PIPE_ALL>();

    for (uint32_t r0 = start; r0 < end; r0 += kTileRows) {
        uint32_t tileRows = end - r0;
        if (tileRows > kTileRows) {
            tileRows = kTileRows;
        }
        const uint32_t tileElems = tileRows * wp;

        LocalTensor<float> in = queIn.AllocTensor<float>();
        LocalTensor<float> out = queOut.AllocTensor<float>();
        LocalTensor<float> cal = queCal.AllocTensor<float>();

        DataCopy(in, gSrc[r0 * wp], tileElems);
        queIn.EnQue(in);
        LocalTensor<float> rows = queIn.DeQue<float>();

        for (uint32_t j = 0; j < tileRows; ++j) {
            const uint32_t obase = j * wp + padl;
            const uint32_t rowBytes = j * wp * (uint32_t)sizeof(float);
            LocalTensor<float> acc = out[obase];

            Gather(acc, rows, offs[0], rowBytes, w);              // 权重 1
            Gather(cal, rows, offs[w], rowBytes, w);              // 权重 4
            Muls(cal, cal, 4.0f, w);
            Add(acc, acc, cal, w);
            Gather(cal, rows, offs[2 * w], rowBytes, w);          // 权重 6
            Muls(cal, cal, 6.0f, w);
            Add(acc, acc, cal, w);
            Gather(cal, rows, offs[3 * w], rowBytes, w);          // 权重 4
            Muls(cal, cal, 4.0f, w);
            Add(acc, acc, cal, w);
            Gather(cal, rows, offs[4 * w], rowBytes, w);          // 权重 1
            Add(acc, acc, cal, w);
        }

        queOut.EnQue(out);
        LocalTensor<float> dstRows = queOut.DeQue<float>();
        DataCopy(gDst[r0 * wp], dstRows, tileElems);

        queCal.FreeTensor(cal);
        queIn.FreeTensor(rows);
        queOut.FreeTensor(dstRows);
    }
}

// 垂直通道：一次搬 kVTileRows+4 整行（连续），做 kVTileRows 行的向量 5-tap。
// 用整行连续搬运而不是跨行 DataCopyParams：跨行版在真机上报 507035（参数语义踩坑），
// 而整行搬运的所有切片起点 ((j*wp)+kPadL)*4 都是 32B 的整数倍，天然对齐。
// 代价只是多搬 16/656 ≈ 2.4% 的补边列。
extern "C" __global__ __aicore__ void denoise_v_kernel(__gm__ uint8_t* src, __gm__ uint8_t* dst,
                                                       uint32_t wp, uint32_t w, uint32_t padl,
                                                       uint32_t rowBase, uint32_t rowCount) {
    GlobalTensor<float> gSrc;
    GlobalTensor<float> gDst;
    gSrc.SetGlobalBuffer((__gm__ float*)src);
    gDst.SetGlobalBuffer((__gm__ float*)dst);

    TPipe pipe;
    TQue<TPosition::VECIN, 1> queIn;
    TQue<TPosition::VECOUT, 1> queOut;
    TQue<TPosition::VECCALC, 1> queCal;
    pipe.InitBuffer(queIn, 1, (kVTileRows + 4) * wp * sizeof(float));
    pipe.InitBuffer(queOut, 1, kVTileRows * wp * sizeof(float));
    pipe.InitBuffer(queCal, 1, w * sizeof(float));

    const uint32_t blocks = GetBlockNum();
    const uint32_t bid = GetBlockIdx();
    if (blocks == 0 || rowCount == 0) {
        return;
    }
    const uint32_t per = rowCount / blocks + ((rowCount % blocks) != 0 ? 1 : 0);
    const uint32_t start = bid * per;
    if (start >= rowCount) {
        return;
    }
    uint32_t end = start + per;
    if (end > rowCount) {
        end = rowCount;
    }

    for (uint32_t i0 = start; i0 < end; i0 += kVTileRows) {
        uint32_t tileRows = end - i0;
        if (tileRows > kVTileRows) {
            tileRows = kVTileRows;
        }
        // 输出行 = rowBase + 2 + i0 + j；源行从 rowBase + i0 起，共 tileRows+4 行
        const uint32_t srcRow0 = rowBase + i0;
        const uint32_t outRow0 = rowBase + 2 + i0;

        LocalTensor<float> in = queIn.AllocTensor<float>();
        LocalTensor<float> out = queOut.AllocTensor<float>();
        LocalTensor<float> tmp = queCal.AllocTensor<float>();

        DataCopy(in, gSrc[srcRow0 * wp], (tileRows + 4) * wp);
        queIn.EnQue(in);
        LocalTensor<float> rows = queIn.DeQue<float>();

        for (uint32_t j = 0; j < tileRows; ++j) {
            LocalTensor<float> r0 = rows[j * wp + padl];
            LocalTensor<float> r1 = rows[(j + 1) * wp + padl];
            LocalTensor<float> r2 = rows[(j + 2) * wp + padl];
            LocalTensor<float> r3 = rows[(j + 3) * wp + padl];
            LocalTensor<float> r4 = rows[(j + 4) * wp + padl];
            LocalTensor<float> acc = out[j * wp + padl];

            Muls(acc, r1, 4.0f, w);
            Muls(tmp, r2, 6.0f, w);
            Add(acc, acc, tmp, w);
            Muls(tmp, r3, 4.0f, w);
            Add(acc, acc, tmp, w);
            Add(acc, acc, r0, w);
            Add(acc, acc, r4, w);
        }

        queOut.EnQue(out);
        LocalTensor<float> res = queOut.DeQue<float>();

        DataCopy(gDst[outRow0 * wp], res, tileRows * wp);

        queCal.FreeTensor(tmp);
        queIn.FreeTensor(rows);
        queOut.FreeTensor(res);
    }
}
