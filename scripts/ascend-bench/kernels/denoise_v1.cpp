// NPU 降噪内核：可分离 5-tap (1,4,6,4,1)，定点整数语义。
//
// 关键设计：设备端**不做除法**。两级的和分别不超过 4080 和 65416，都 < 2^24，
// 用 float32 表示是精确的，因此 NPU 与 CPU 参考实现逐位一致由构造保证。
// 最终的一次性 (x+128)>>8 在主机侧完成。
//
// 输入是已做过边缘复制补边的浮点平面（主机侧构造），因此内核里没有边界分支：
//   P    : WP x HP，有效区位于 (yp in [2, 2+H), xp in [PADL, PADL+W))
//   H 通道: P1[yp][xp] = 1*a + 4*b + 6*c + 4*d + 1*e   （沿 x）
//   V 通道: P2[yp][xp] = 1*A + 4*B + 6*C + 4*D + 1*E   （沿 y）

#include "kernel_operator.h"

using namespace AscendC;

namespace {

constexpr uint32_t kPadL = 8;   // 左补边（同时保证 32B 对齐：8 float = 32 B）
constexpr uint32_t kPadT = 2;   // 上补边

}  // namespace

// 水平通道：每行读取一次，标量 5-tap。行宽 WP 是 32B 的整数倍，DataCopy 天然对齐。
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
    pipe.InitBuffer(queIn, 1, wp * sizeof(float));
    pipe.InitBuffer(queOut, 1, wp * sizeof(float));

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

    for (uint32_t r = start; r < end; ++r) {
        LocalTensor<float> in = queIn.AllocTensor<float>();
        LocalTensor<float> out = queOut.AllocTensor<float>();

        DataCopy(in, gSrc[r * wp], wp);
        queIn.EnQue(in);
        LocalTensor<float> row = queIn.DeQue<float>();

        for (uint32_t x = 0; x < wp; ++x) {
            out.SetValue(x, 0.0f);
        }
        for (uint32_t i = 0; i < w; ++i) {
            const uint32_t x = padl + i;
            const float v = row.GetValue(x - 2) + 4.0f * row.GetValue(x - 1) +
                            6.0f * row.GetValue(x) + 4.0f * row.GetValue(x + 1) +
                            row.GetValue(x + 2);
            out.SetValue(x, v);
        }

        queOut.EnQue(out);
        LocalTensor<float> dstRow = queOut.DeQue<float>();
        DataCopy(gDst[r * wp], dstRow, w == 0 ? 0 : wp);

        queIn.FreeTensor(row);
        queOut.FreeTensor(dstRow);
    }
}

// 垂直通道：纯向量 5-tap。切片起点 (row*wp + padl) 是 32B 的整数倍，
// 长度 w*4 也是 32B 的整数倍，所以全部是对齐访问。
extern "C" __global__ __aicore__ void denoise_v_kernel(__gm__ uint8_t* src, __gm__ uint8_t* dst,
                                                       uint32_t wp, uint32_t w, uint32_t padl,
                                                       uint32_t rowBase, uint32_t rowCount) {
    GlobalTensor<float> gSrc;
    GlobalTensor<float> gDst;
    gSrc.SetGlobalBuffer((__gm__ float*)src);
    gDst.SetGlobalBuffer((__gm__ float*)dst);

    TPipe pipe;
    TQue<TPosition::VECIN, 5> queIn;
    TQue<TPosition::VECOUT, 1> queOut;
    TQue<TPosition::VECCALC, 1> queCal;
    pipe.InitBuffer(queIn, 5, w * sizeof(float));
    pipe.InitBuffer(queOut, 1, w * sizeof(float));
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

    for (uint32_t i = start; i < end; ++i) {
        // 输出行在整块缓冲里的绝对行号；它用到的 5 个源行是 outRow-2 .. outRow+2
        const uint32_t outRow = rowBase + 2 + i;

        LocalTensor<float> s0 = queIn.AllocTensor<float>();
        LocalTensor<float> s1 = queIn.AllocTensor<float>();
        LocalTensor<float> s2 = queIn.AllocTensor<float>();
        LocalTensor<float> s3 = queIn.AllocTensor<float>();
        LocalTensor<float> s4 = queIn.AllocTensor<float>();

        DataCopy(s0, gSrc[(outRow - 2) * wp + padl], w);
        DataCopy(s1, gSrc[(outRow - 1) * wp + padl], w);
        DataCopy(s2, gSrc[outRow * wp + padl], w);
        DataCopy(s3, gSrc[(outRow + 1) * wp + padl], w);
        DataCopy(s4, gSrc[(outRow + 2) * wp + padl], w);

        queIn.EnQue(s0);
        queIn.EnQue(s1);
        queIn.EnQue(s2);
        queIn.EnQue(s3);
        queIn.EnQue(s4);
        LocalTensor<float> r0 = queIn.DeQue<float>();
        LocalTensor<float> r1 = queIn.DeQue<float>();
        LocalTensor<float> r2 = queIn.DeQue<float>();
        LocalTensor<float> r3 = queIn.DeQue<float>();
        LocalTensor<float> r4 = queIn.DeQue<float>();

        LocalTensor<float> acc = queOut.AllocTensor<float>();
        LocalTensor<float> tmp = queCal.AllocTensor<float>();

        Muls(acc, r1, 4.0f, w);
        Muls(tmp, r2, 6.0f, w);
        Add(acc, acc, tmp, w);
        Muls(tmp, r3, 4.0f, w);
        Add(acc, acc, tmp, w);
        Add(acc, acc, r0, w);
        Add(acc, acc, r4, w);

        queOut.EnQue(acc);
        LocalTensor<float> res = queOut.DeQue<float>();
        DataCopy(gDst[outRow * wp + padl], res, w);

        queCal.FreeTensor(tmp);
        queOut.FreeTensor(res);
        queIn.FreeTensor(r0);
        queIn.FreeTensor(r1);
        queIn.FreeTensor(r2);
        queIn.FreeTensor(r3);
        queIn.FreeTensor(r4);
    }
}
