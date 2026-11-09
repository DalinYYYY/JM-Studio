import QtQuick
import QtQuick3D

/* 关节三维视图: 外壳(静止) + 转子 + 输出端(按减速比联动)。
 *
 * 坐标约定: 每个 .glb 由 tools/cad/step_to_glb.py 导出, 单位米、Y 轴向上、
 * 且已把几何移到各自回转轴的原点上 —— 因此这里只需绕 spinAxis 转 eulerRotation
 * 即可, 不需要在 QML 里算偏移。
 *
 * 所有可调项都暴露成 root 的属性, 由 motor3d_panel.py 按 model_config.json 注入,
 * 换机型(新减速比/新颜色/新资产路径)只改配置, 不动本文件。
 */
Item {
    id: root

    // ---- 资产 (由 Python 注入) ----
    property url housingSource: ""
    property url rotorSource: ""
    property url outputSource: ""

    // ---- 外观 ----
    // 注意: PyQt6 的 Qt 没带 HDR 图像插件, lightProbe(IBL) 加载不进来,
    // 所以这里金属度不能给高(高金属度没有环境反射就会发黑), 靠三盏灯出体积感。
    property color housingColor: "#7E8794"
    property real housingMetalness: 0.2
    property real housingRoughness: 0.45
    property color rotorColor: "#2C7FA8"
    property real rotorMetalness: 0.25
    property real rotorRoughness: 0.4
    property color outputColor: "#C08A32"
    property real outputMetalness: 0.3
    property real outputRoughness: 0.35
    property color clearColor: "#0B1018"

    // ---- 运动 ----
    property real rotorDeg: 0
    property real outputDeg: 0
    property bool housingVisible: true
    property bool zUp: false

    // ---- 相机 ----
    property real yaw: -32
    property real pitch: 16
    property real distance: 0.42
    // 地面(Qt 内置 #Rectangle 是 100 单位见方, 所以这里要用很小的缩放)
    property real groundY: -0.002
    property real groundScale: 0.004

    View3D {
        id: view
        anchors.fill: parent
        camera: camera

        environment: SceneEnvironment {
            backgroundMode: SceneEnvironment.Color
            clearColor: root.clearColor
            antialiasingMode: SceneEnvironment.MSAA
            antialiasingQuality: SceneEnvironment.High
            tonemapMode: SceneEnvironment.TonemapModeFilmic
            aoStrength: 0
        }

        PerspectiveCamera {
            id: camera
            // 绕原点升高俯视: 模型保持直立, 地面始终是平的, 拖拽只改视角
            position: Qt.vector3d(
                0,
                root.distance * Math.sin(root.pitch * Math.PI / 180.0),
                root.distance * Math.cos(root.pitch * Math.PI / 180.0))
            eulerRotation.x: -root.pitch
            fieldOfView: 38
            clipNear: 0.005
            clipFar: 50
        }

        // 主光: 唯一投影光(第二盏投影光会把帧率砍半)
        DirectionalLight {
            eulerRotation.x: -42
            eulerRotation.y: 38
            brightness: 1.15
            castsShadow: true
            shadowMapQuality: Light.ShadowMapQualityHigh
            shadowFactor: 80
            shadowBias: 0.15
        }
        // 补光: 只提亮暗部, 不投影
        DirectionalLight {
            eulerRotation.x: -8
            eulerRotation.y: -145
            brightness: 0.45
            castsShadow: false
        }
        // 轮廓光: 勾出边缘, 没有 IBL 时全靠它撑立体感
        DirectionalLight {
            eulerRotation.x: 62
            eulerRotation.y: 180
            brightness: 0.32
            castsShadow: false
        }

        // 转台式交互: 相机固定, 模型绕自身轴转 —— 光照不跟着跑, 手感稳定
        Node {
            id: turntable
            eulerRotation.y: root.yaw

            Node {
                id: axisFix
                eulerRotation.x: root.zUp ? -90 : 0

                Node {
                    id: housingNode
                    visible: root.housingVisible
                    Model {
                        source: root.housingSource
                        materials: PrincipledMaterial {
                            baseColor: root.housingColor
                            metalness: root.housingMetalness
                            roughness: root.housingRoughness
                        }
                    }
                }

                Node {
                    id: rotorNode
                    eulerRotation: root.zUp
                                  ? Qt.vector3d(0, 0, root.rotorDeg)
                                  : Qt.vector3d(0, root.rotorDeg, 0)
                    Model {
                        source: root.rotorSource
                        materials: PrincipledMaterial {
                            baseColor: root.rotorColor
                            metalness: root.rotorMetalness
                            roughness: root.rotorRoughness
                        }
                    }
                }

                Node {
                    id: outputNode
                    eulerRotation: root.zUp
                                  ? Qt.vector3d(0, 0, root.outputDeg)
                                  : Qt.vector3d(0, root.outputDeg, 0)
                    Model {
                        source: root.outputSource
                        materials: PrincipledMaterial {
                            baseColor: root.outputColor
                            metalness: root.outputMetalness
                            roughness: root.outputRoughness
                        }
                    }
                }
            }
        }

        // 地面: 接住阴影, 让模型有落地的实感
        Model {
            source: "#Rectangle"
            eulerRotation.x: -90
            position: Qt.vector3d(0, root.groundY, 0)
            scale: Qt.vector3d(root.groundScale, root.groundScale, 1)
            materials: PrincipledMaterial {
                baseColor: "#2A3345"
                metalness: 0.0
                roughness: 0.95
            }
        }

        MouseArea {
            anchors.fill: parent
            property real lastX: 0
            property real lastY: 0
            onPressed: (mouse) => { lastX = mouse.x; lastY = mouse.y }
            onPositionChanged: (mouse) => {
                if (!pressed) return
                root.yaw += (mouse.x - lastX) * 0.45
                root.pitch = Math.max(-80, Math.min(80, root.pitch + (mouse.y - lastY) * 0.35))
                lastX = mouse.x
                lastY = mouse.y
            }
            onWheel: (wheel) => {
                var d = root.distance * (wheel.angleDelta.y > 0 ? 0.9 : 1.1)
                root.distance = Math.max(0.08, Math.min(3.0, d))
            }
        }
    }
}
