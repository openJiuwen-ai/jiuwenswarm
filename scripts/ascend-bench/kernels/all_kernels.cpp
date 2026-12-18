// 单一编译单元：把三个核函数合并到一个 TU。
//
// 原因：CANN 的 kernel 直调在每个 TU 里都会发出 g_tilingKey 这个全局符号，
// 三个内核分别编译再链接会触发 "duplicate symbol: g_tilingKey"，
// 且 --allow-multiple-definition / -z muldefs 都无法绕过（该符号在设备侧段里）。
// 合并成一个 TU 是官方多内核工程之外的可行做法，行为与分开编译一致。

#include "fill_rate.cpp"
#include "tex_sample.cpp"
#include "overdraw.cpp"
