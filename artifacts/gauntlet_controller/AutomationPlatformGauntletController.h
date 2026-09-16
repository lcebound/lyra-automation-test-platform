#pragma once

#include "CoreMinimal.h"
#include "GauntletTestController.h"
#include "AutomationPlatformGauntletController.generated.h"

UCLASS()
class LYRAGAME_API UAutomationPlatformGauntletController : public UGauntletTestController
{
	GENERATED_BODY()

private:
	float WarmupSeconds = 3.0f;
	float ProfileSeconds = 15.0f;

	UFUNCTION()
	void StartTesting();

	void StartProfiling();

	UFUNCTION()
	void StopProfiling();

	void StopTesting();

protected:
	virtual void OnTick(float DeltaTime) override;

public:
	virtual void OnPostMapChange(UWorld* World) override;
};
