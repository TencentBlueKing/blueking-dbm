package metadata

import (
	metacontroller "k8s-dbs/metadata/api/controller"
	routerutil "k8s-dbs/router/util"

	"github.com/gin-gonic/gin"
	"gorm.io/gorm"
)

// BuildVMClusterBindingMetaRouter 注册 VM 集群绑定元数据接口。
func BuildVMClusterBindingMetaRouter(db *gorm.DB, baseRouter *gin.RouterGroup) {
	controller := buildVMClusterBindingController(db)
	group := baseRouter.Group(BasePath).Group("/vm_cluster_binding")
	group.POST("", controller.CreateBinding)
	group.POST("/unbind", controller.Unbind)
	group.GET("", controller.ListBindings)
}

func buildVMClusterBindingController(db *gorm.DB) *metacontroller.VMClusterBindingController {
	return metacontroller.NewVMClusterBindingController(routerutil.BuildVMClusterBindingProvider(db))
}

func init() {
	routerutil.RegisterAPIRouterBuilder(BuildVMClusterBindingMetaRouter)
}
